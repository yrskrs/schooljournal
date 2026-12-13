import datetime
from django.test import TestCase
from django.urls import reverse

from apps.accounts.models import User
from apps.curriculum.models import AcademicYear, Semester, StudentClass, Subject, Student, ClassEnrollment
from apps.importers.services.pdf_service import JournalPDFExportService
from apps.journals.models import Journal, Lesson, Grade, LessonType, GradeAPIConnection, AuditLog
from apps.journals.services.nz_service import NZService
from apps.schools.models import School
from scripts.nz_structure_parser import parse_nz_journal_structure, inspect_local_project, compare_nz_vs_local


class NZColumnsAndLinksTests(TestCase):
    def setUp(self):
        self.school = School.objects.create(name="Ліцей Тест")
        self.other_school = School.objects.create(name="Інша Школа")
        self.admin = User.objects.create_user(
            username="school_admin_test",
            password="Password123!",
            role=User.Role.SCHOOL_ADMIN,
            school=self.school,
        )
        self.teacher = User.objects.create_user(
            username="teacher_col_test",
            password="Password123!",
            role=User.Role.TEACHER,
            school=self.school,
        )
        self.year = AcademicYear.objects.create(
            school=self.school,
            name="2026/2027",
            start_date=datetime.date(2026, 9, 1),
            end_date=datetime.date(2027, 6, 30),
            is_current=True,
        )
        self.sem1 = Semester.objects.create(
            academic_year=self.year,
            number=1,
            name="I семестр",
            start_date=datetime.date(2026, 9, 1),
            end_date=datetime.date(2026, 12, 31),
        )
        self.student_class = StudentClass.objects.create(
            school=self.school,
            academic_year=self.year,
            name="7-А",
            grade_level=7,
            letter="А",
        )
        self.other_year = AcademicYear.objects.create(
            school=self.other_school,
            name="2026/2027",
            start_date=datetime.date(2026, 9, 1),
            end_date=datetime.date(2027, 6, 30),
            is_current=True,
        )
        self.other_class = StudentClass.objects.create(
            school=self.other_school,
            academic_year=self.other_year,
            name="7-Б",
            grade_level=7,
            letter="Б",
        )
        self.subject = Subject.objects.create(school=self.school, name="Фізика")
        self.journal = Journal.objects.create(
            school=self.school,
            academic_year=self.year,
            student_class=self.student_class,
            subject=self.subject,
            teacher=self.teacher,
        )
        self.student = Student.objects.create(
            school=self.school,
            last_name="Тестенко",
            first_name="Іван",
            nz_student_id="st_1",
        )
        ClassEnrollment.objects.create(student=self.student, student_class=self.student_class, is_active=True)

    def test_superadmin_students_export_links_and_isolation(self):
        self.client.force_login(self.admin)
        url = reverse('portal:superadmin_students') + f'?school_id={self.school.pk}&class_id={self.student_class.pk}'
        resp = self.client.get(url)
        self.assertEqual(resp.status_code, 200)
        export_url = reverse('portal:export_class_students')
        self.assertContains(resp, f'{export_url}?class_id={self.student_class.pk}&format=xlsx')
        self.assertContains(resp, f'{export_url}?class_id={self.student_class.pk}&format=csv')

        xlsx_resp = self.client.get(export_url, {'class_id': self.student_class.pk, 'format': 'xlsx'})
        self.assertEqual(xlsx_resp.status_code, 200)
        csv_resp = self.client.get(export_url, {'class_id': self.student_class.pk, 'format': 'csv'})
        self.assertEqual(csv_resp.status_code, 200)

        # School admin cannot export another school's class
        foreign_resp = self.client.get(export_url, {'class_id': self.other_class.pk, 'format': 'xlsx'})
        self.assertEqual(foreign_resp.status_code, 404)

    def test_integrations_mismatch_banner_uses_existing_card_id(self):
        conn = GradeAPIConnection.objects.create(
            journal=self.journal,
            source='schooltest',
            name='Тести',
            url='http://127.0.0.1:8080/api/v2/journal/grades/',
            api_key='synthetic-key',
            contract_version=2,
            source_class_id='99',
            roster_cache={'classes': [{'id': '99', 'name': '8-Б'}], 'subjects': [], 'capabilities': []},
        )
        self.client.force_login(self.teacher)
        resp = self.client.get(reverse('portal:journal_integrations', kwargs={'journal_id': self.journal.pk}) + '?advanced=1')
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, f'connectionCard_{conn.pk}')
        self.assertNotContains(resp, f'editConnection_{conn.pk}')

    def test_journal_detail_renders_all_column_captions_semester_exports_and_checkmark(self):
        Lesson.objects.create(
            journal=self.journal, date=datetime.date(2026, 9, 10), lesson_number=1,
            topic="Лабораторна №1", lesson_type=LessonType.LAB, semester=self.sem1,
        )
        Lesson.objects.create(
            journal=self.journal, date=datetime.date(2026, 9, 17), lesson_number=1,
            topic="Залік з механіки", lesson_type=LessonType.EXAM, semester=self.sem1,
        )
        l_custom = Lesson.objects.create(
            journal=self.journal, date=datetime.date(2026, 9, 24), lesson_number=1,
            topic="Перевірка зошитів", lesson_type=LessonType.ORDINARY,
            column_label="Зошит", nus_index="ГР1", semester=self.sem1,
        )
        self.client.force_login(self.teacher)
        resp = self.client.get(reverse('portal:journal_detail', kwargs={'journal_id': self.journal.pk}) + f'?semester_id={self.sem1.pk}')
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, '>Лаб<')
        self.assertContains(resp, '>Залік<')
        self.assertContains(resp, '>Зошит<')
        self.assertContains(resp, 'ГР1')
        self.assertContains(resp, 'data-value="√"')
        self.assertContains(resp, f'/export/xlsx/?semester_id={self.sem1.pk}')
        self.assertContains(resp, f'/export/pdf/?semester_id={self.sem1.pk}')

        # Submitting √ via update_grade succeeds
        g_resp = self.client.post(
            reverse('portal:update_grade', kwargs={'journal_id': self.journal.pk}),
            {'lesson_id': l_custom.pk, 'student_id': self.student.pk, 'value': '√'},
        )
        self.assertEqual(g_resp.status_code, 200)
        self.assertEqual(Grade.objects.get(lesson=l_custom, student=self.student).value, '√')

        # PDF export handles all column types including LAB, EXAM, and custom column_label
        pdf_bytes = JournalPDFExportService.generate_journal_pdf(self.journal, semester=self.sem1)
        self.assertTrue(pdf_bytes.startswith(b'%PDF'))

    def test_login_forms_have_busy_labels(self):
        resp = self.client.get(reverse('login'))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'data-busy-label="Перевірка акаунта nz.ua…"')
        self.assertContains(resp, 'data-busy-label="Вхід у журнал…"')

    def test_nz_parser_imports_column_captions_and_checkmark(self):
        html = """<!doctype html><html><body>
        <select id="semester"><option selected>I семестр 2026/2027</option></select>
        <table class="point-table" id="journalList">
          <thead><tr>
            <td>#</td><td class="pt-theme">ПІБ учня</td>
            <td class="pt-point pt-red-line"><span><a href="/journal/add-edit-lesson?schedule=501&journal=888">10</a><span class="pt-month">Вер.</span><span class="pt-sem-head"> С/р </span></span></td>
            <td class="pt-point"><span><a href="/journal/add-edit-lesson?schedule=502&journal=888">17</a><span class="pt-kr-head"> К/р </span></span></td>
            <td class="pt-point"><span><a href="/journal/add-edit-lesson?schedule=503&journal=888" title="ГР1 Досліджує">Тем</a><span class="pt-tr-head"> Тем </span></span></td>
          </tr></thead>
          <tbody><tr>
            <td>1</td><td class="pt-theme" data-student-id="st_1">Тестенко Іван</td>
            <td class="pt-point"><input class="mark-cell" data-mark-id="15" value="10"></td>
            <td class="pt-point"><input class="mark-cell" data-mark-id="31" value="√"></td>
            <td class="pt-tr pt-point"><input class="mark-cell" data-mark-id="16" value="11"></td>
          </tr></tbody>
        </table>
        <div class="homework-row"><div class="homework__item"></div><div class="homework__item">Дата</div><div class="homework__item">№ уроку</div><div class="homework__item">Дистанційне завдання</div><div class="homework__item">Тема уроку</div><div class="homework__item">Домашнє завдання</div><div class="homework__item">Заміна</div></div>
        <div class="homework-row"><div class="homework__item"><a href="/journal/add-edit-home-task?schedule=501&journal=888">Змінити</a></div><div class="homework__item">10 вересня</div><div class="homework__item">1</div><div class="homework__item"></div><div class="homework__item">Самостійна</div><div class="homework__item"></div><div class="homework__item"></div></div>
        <div class="homework-row"><div class="homework__item"><a href="/journal/add-edit-home-task?schedule=502&journal=888">Змінити</a></div><div class="homework__item">17 вересня</div><div class="homework__item">2</div><div class="homework__item"></div><div class="homework__item">Контрольна</div><div class="homework__item"></div><div class="homework__item"></div></div>
        </body></html>"""

        service = NZService()
        stats = service.import_journal_to_local('888', self.journal, user=self.teacher, html_content=html)
        self.assertEqual(stats['lessons_synced'], 3)
        self.assertEqual(stats['grades_synced'], 3)

        l_sr = Lesson.objects.get(journal=self.journal, nz_schedule_id='501')
        l_kr = Lesson.objects.get(journal=self.journal, nz_schedule_id='502')
        l_tem = Lesson.objects.get(journal=self.journal, nz_schedule_id='503')

        self.assertEqual(l_sr.lesson_type, LessonType.QUIZ)
        self.assertEqual(l_sr.column_label, 'С/р')
        self.assertEqual(l_kr.lesson_type, LessonType.TEST)
        self.assertEqual(l_kr.column_label, 'К/р')
        self.assertEqual(l_tem.lesson_type, LessonType.THEMATIC)
        self.assertEqual(l_tem.column_label, 'Тем')
        self.assertEqual(l_tem.nus_index, 'ГР1 Досліджує')
        self.assertEqual(l_tem.date, datetime.date(2026, 9, 17))

        self.assertEqual(Grade.objects.get(lesson=l_kr, student=self.student).value, '√')

    def test_structure_parser_is_privacy_safe_and_detects_fixed_gaps(self):
        html = """<table class="point-table"><thead><tr><td>#</td><td class="pt-theme">ПІБ</td>
        <td class="pt-point"><a href="/journal/add-edit-lesson?schedule=10&journal=20">5</a><span class="pt-sem-head"> С/р </span></td></tr></thead>
        <tbody><tr><td>1</td><td class="pt-theme" data-student-id="999">Секретний Учень</td><td class="pt-point"><input class="mark-cell" value="12"></td></tr></tbody></table>"""
        nz_data = parse_nz_journal_structure(html)
        local_data = inspect_local_project()
        report = compare_nz_vs_local(nz_data, local_data)

        import json
        dumped = json.dumps(report, ensure_ascii=False)
        self.assertNotIn('Секретний Учень', dumped)
        self.assertNotIn('999', dumped)
        self.assertTrue(local_data['nz_column_type_detects_sr'])
        self.assertTrue(local_data['nz_column_type_detects_kr'])
        self.assertTrue(local_data['nz_column_type_detects_tem_abbr'])
        self.assertEqual(local_data['missing_thead_types'], [])

    def test_lesson_type_filter_thematic_average_and_journal_settings(self):
        l1 = Lesson.objects.create(
            journal=self.journal, date=datetime.date(2026, 9, 5), lesson_number=1,
            topic="До тематичної", lesson_type=LessonType.ORDINARY, semester=self.sem1,
        )
        l_tem = Lesson.objects.create(
            journal=self.journal, date=datetime.date(2026, 9, 10), lesson_number=1,
            topic="Тематична 1", lesson_type=LessonType.THEMATIC, semester=self.sem1,
        )
        l2 = Lesson.objects.create(
            journal=self.journal, date=datetime.date(2026, 9, 15), lesson_number=1,
            topic="Самостійна після", lesson_type=LessonType.QUIZ, semester=self.sem1,
        )
        Grade.objects.create(lesson=l1, student=self.student, value='4')
        Grade.objects.create(lesson=l_tem, student=self.student, value='6')
        Grade.objects.create(lesson=l2, student=self.student, value='12')

        self.client.force_login(self.teacher)
        detail_url = reverse('portal:journal_detail', kwargs={'journal_id': self.journal.pk})

        # Lesson type filter keeps only QUIZ column
        filtered = self.client.get(detail_url, {'semester_id': self.sem1.pk, 'lesson_type': LessonType.QUIZ})
        self.assertEqual(filtered.status_code, 200)
        self.assertEqual([l.pk for l in filtered.context['lessons']], [l2.pk])

        # Average mode 'thematic' computes average only from grades after last thematic (12.0, not (4+12)/2 = 8.0)
        thematic_avg = self.client.get(detail_url, {'semester_id': self.sem1.pk, 'avg_mode': 'thematic'})
        self.assertEqual(thematic_avg.status_code, 200)
        self.assertEqual(thematic_avg.context['student_averages'][self.student.pk], 12.0)

        period_avg = self.client.get(detail_url, {'semester_id': self.sem1.pk, 'avg_mode': 'period'})
        self.assertEqual(period_avg.context['student_averages'][self.student.pk], 8.0)

        # Journal settings modal update by owner
        settings_url = reverse('portal:journal_settings', kwargs={'journal_id': self.journal.pk})
        post_resp = self.client.post(settings_url, {'allows_override_teacher': 'on', 'is_archived': 'on'})
        self.assertEqual(post_resp.status_code, 302)
        self.journal.refresh_from_db()
        self.assertTrue(self.journal.allows_override_teacher)
        self.assertTrue(self.journal.is_archived)

        # Non-owner teacher in same school cannot change journal settings
        other_teacher = User.objects.create_user(
            username='other_teacher_settings', password='Password123!',
            role=User.Role.TEACHER, school=self.school,
        )
        self.client.force_login(other_teacher)
        forbidden = self.client.post(settings_url, {'allows_override_teacher': ''})
        self.assertEqual(forbidden.status_code, 403)

    def test_owner_can_reopen_archived_journal_settings(self):
        self.client.force_login(self.teacher)
        url = reverse('portal:journal_settings', kwargs={'journal_id': self.journal.pk})
        self.assertEqual(self.client.post(url, {'is_archived': 'on'}).status_code, 302)
        self.journal.refresh_from_db()
        self.assertTrue(self.journal.is_archived)

        # An archived journal stays readable and keeps the owner's settings control.
        detail = self.client.get(reverse('portal:journal_detail', kwargs={'journal_id': self.journal.pk}))
        self.assertEqual(detail.status_code, 200)
        self.assertContains(detail, 'journalSettingsModal')

        # The owner can clear the archive flag again.
        self.assertEqual(self.client.post(url, {}).status_code, 302)
        self.journal.refresh_from_db()
        self.assertFalse(self.journal.is_archived)
        self.assertFalse(self.journal.allows_override_teacher)

    def test_journal_settings_is_post_only_and_audited(self):
        self.client.force_login(self.teacher)
        url = reverse('portal:journal_settings', kwargs={'journal_id': self.journal.pk})
        self.assertEqual(self.client.get(url).status_code, 405)
        self.assertEqual(self.client.post(url, {'allows_override_teacher': 'on'}).status_code, 302)
        self.journal.refresh_from_db()
        self.assertTrue(self.journal.allows_override_teacher)
        log = AuditLog.objects.filter(target_model='Journal', target_id=str(self.journal.pk)).latest('pk')
        self.assertEqual(log.changes['allows_override_teacher'], {'old': False, 'new': True})

    def test_invalid_journal_display_filters_fall_back(self):
        self.client.force_login(self.teacher)
        detail_url = reverse('portal:journal_detail', kwargs={'journal_id': self.journal.pk})
        response = self.client.get(detail_url, {'lesson_type': 'NO_SUCH_TYPE', 'avg_mode': 'NO_SUCH_MODE'})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['selected_lesson_type'], 'all')
        self.assertEqual(response.context['avg_mode'], 'period')

    def test_thematic_average_without_thematic_uses_all_lessons(self):
        first = Lesson.objects.create(journal=self.journal, date=datetime.date(2026, 9, 5),
            lesson_number=1, topic='Перший', lesson_type=LessonType.ORDINARY, semester=self.sem1)
        second = Lesson.objects.create(journal=self.journal, date=datetime.date(2026, 9, 8),
            lesson_number=1, topic='Другий', lesson_type=LessonType.ORDINARY, semester=self.sem1)
        Grade.objects.create(lesson=first, student=self.student, value='4')
        Grade.objects.create(lesson=second, student=self.student, value='8')
        self.client.force_login(self.teacher)
        response = self.client.get(reverse('portal:journal_detail', kwargs={'journal_id': self.journal.pk}),
            {'semester_id': self.sem1.pk, 'avg_mode': 'thematic'})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['student_averages'][self.student.pk], 6.0)
