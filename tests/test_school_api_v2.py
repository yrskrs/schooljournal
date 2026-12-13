import datetime as dt
from unittest.mock import patch
from django.test import TestCase, override_settings
from django.urls import reverse
from apps.journals.models import GradeAPIConnection, GradeStudentMapping, Grade, ExternalGrade, ExtraStudent, Lesson
from apps.journals.services.external_grades import import_grade_records, ExternalAPIError
from school_sync.django_backend import operate, cycle
from tests import test_journal_workflows as workflows

class SchoolAPIV2Tests(TestCase):
    def setUp(self):
        workflows.JournalWorkflowsTests.setUp(self)
        self.connection=GradeAPIConnection.objects.create(journal=self.journal,name='Вигадані тести', source='schooltest',contract_version=2,
            source_class_id='7',source_subject_id='3',url='http://schooltest-api:8000/api/v2/journal/grades/',api_key='synthetic')
        GradeStudentMapping.objects.create(connection=self.connection,external_id='41',student=self.student)
    def row(self, **extra):
        data = dict(source='schooltest',id='synthetic-session-student',student_id=41,class_id=7,subject_id=3,work_id=9,
            title='Вигаданий тест',points=8,max_points=12,value='8',grading_scale=12,date=self.l1.date.isoformat(),
            status='final',updated_at='2026-10-10T12:00:00+03:00',attempt_id=1,is_ai=False,approved_by_teacher=True)
        data.update(extra)
        return data
    def pull(self, row):
        return import_grade_records(self.connection,[row],self.teacher,self.year.start_date,self.year.end_date)
    def test_repeat_and_correction_update_one_import(self):
        self.assertEqual(self.pull(self.row()).counts['added'],1)
        self.assertEqual(self.pull(self.row()).counts['unchanged'],1)
        row=self.row();row.update(value='10',points=10,updated_at='2026-10-10T13:00:00+03:00',attempt_id=2)
        self.assertEqual(self.pull(row).counts['updated'],1)
        self.assertEqual(Grade.objects.count(),1);self.assertEqual(Grade.objects.get().value,'10');self.assertEqual(ExternalGrade.objects.count(),1)
        self.assertEqual(self.pull(self.row()).counts['errors'],1);self.assertEqual(Grade.objects.get().value,'10')
    def test_manual_grade_and_manual_edit_are_preserved(self):
        Grade.objects.create(lesson=self.l1,student=self.student,value='11',created_by=self.teacher)
        self.assertEqual(self.pull(self.row()).counts['conflicts'],1);self.assertEqual(Grade.objects.get().value,'11')
        Grade.objects.all().delete();ExternalGrade.objects.all().delete();self.pull(self.row())
        self.client.post(reverse('portal:update_grade',kwargs={'journal_id':self.journal.pk}),{'lesson_id':self.l1.pk,'student_id':self.student.pk,'value':'8'})
        row=self.row();row.update(value='10',points=10,updated_at='2026-10-10T13:00:00+03:00')
        self.assertEqual(self.pull(row).counts['conflicts'],1);self.assertEqual(Grade.objects.get().value,'8')

    def test_best_older_attempt_corrects_last_import_without_duplicate_or_stale_revision(self):
        # The old exporter sent the last (lower) mark. The corrected exporter
        # retains that record's revision while selecting the best older attempt.
        last = self.row(value='6', points=6, attempt_id=20,
                        updated_at='2026-10-10T13:00:00+03:00')
        self.assertEqual(self.pull(last).counts['added'], 1)
        best = self.row(value='10', points=10, attempt_id=10,
                        updated_at='2026-10-10T13:00:00+03:00')
        log = self.pull(best)
        self.assertEqual(log.counts['errors'], 0)
        self.assertEqual(log.counts['updated'], 1)
        self.assertEqual(Grade.objects.get().value, '10')
        self.assertEqual(Grade.objects.count(), 1)
        self.assertEqual(ExternalGrade.objects.count(), 1)
        self.assertEqual(ExternalGrade.objects.get().source_payload['attempt_id'], 10)
        self.assertEqual(self.pull(best).counts['unchanged'], 1)

    def test_updated_revision_with_completion_date_change_is_accepted(self):
        first = self.row(value='7', points=7, attempt_id=1,
                         date=self.l1.date.isoformat(),
                         updated_at='2026-09-05T12:00:00+03:00')
        self.assertEqual(self.pull(first).counts['added'], 1)
        second = self.row(value='10', points=10, attempt_id=2,
                          date=self.l2.date.isoformat(),
                          updated_at='2026-10-10T12:00:00+03:00')
        log = self.pull(second)
        self.assertEqual(log.counts['errors'], 0)
        self.assertEqual(log.counts['updated'], 1)
        self.assertEqual(Grade.objects.get().value, '10')

    def test_best_attempt_correction_preserves_manual_grade(self):
        self.pull(self.row(value='6', points=6, attempt_id=20))
        grade = Grade.objects.get()
        grade.value = '9'
        grade.save()
        log = self.pull(self.row(value='10', points=10, attempt_id=10))
        self.assertEqual(log.counts['conflicts'], 1)
        self.assertEqual(Grade.objects.get().value, '9')

    def seed_session_on_two_historical_lessons(self):
        from apps.journals.models import GradeLessonAssignment
        from apps.journals.services.grade_placement import work_key
        GradeStudentMapping.objects.create(connection=self.connection, external_id='42', student=self.empty_student)
        first = self.row(id='schooltest:session:901:student:41', date=self.l1.date.isoformat())
        second = self.row(id='schooltest:session:901:student:42', student_id=42,
                          date=self.l2.date.isoformat(), attempt_id=2)
        self.assertEqual(self.pull(first).counts['added'], 1)
        choice = GradeLessonAssignment.objects.create(connection=self.connection,
            work_key=work_key(self.connection, second), lesson=self.l2, selected_by=self.teacher)
        self.assertEqual(self.pull(second).counts['added'], 1)
        choice.delete()
        return first, second

    def test_repeat_preserves_each_existing_lesson_in_historically_split_session(self):
        first, second = self.seed_session_on_two_historical_lessons()
        before = list(ExternalGrade.objects.order_by('pk').values_list('pk', 'student_id', 'lesson_id'))
        for rows in ([first, second], [second, first]):
            log = import_grade_records(self.connection, rows, self.teacher,
                self.year.start_date, self.year.end_date)
            self.assertEqual(log.counts['errors'], 0)
            self.assertEqual(log.counts['unchanged'], 2)
            self.assertEqual(list(ExternalGrade.objects.order_by('pk').values_list(
                'pk', 'student_id', 'lesson_id')), before)
        self.assertEqual(Grade.objects.count(), 2)

    def test_correction_updates_original_lesson_in_historically_split_session(self):
        first, _ = self.seed_session_on_two_historical_lessons()
        first.update(value='10', points=10, attempt_id=3,
                     updated_at='2026-10-10T14:00:00+03:00')
        log = self.pull(first)
        self.assertEqual(log.counts['errors'], 0)
        self.assertEqual(log.counts['updated'], 1)
        self.assertEqual(Grade.objects.get(student=self.student).lesson_id, self.l1.pk)
        self.assertEqual(Grade.objects.get(student=self.student).value, '10')
        self.assertEqual(Grade.objects.get(student=self.empty_student).lesson_id, self.l2.pk)

    def test_historical_lesson_preservation_does_not_reassign_student_or_manual_mark(self):
        first, _ = self.seed_session_on_two_historical_lessons()
        changed = {**first, 'student_id': 42}
        self.assertEqual(self.pull(changed).counts['errors'], 1)
        Grade.objects.filter(student=self.student).update(value='11', import_record=None)
        first.update(value='10', points=10, updated_at='2026-10-10T14:00:00+03:00')
        log = self.pull(first)
        self.assertEqual(log.counts['errors'], 0)
        self.assertEqual(log.counts['conflicts'], 1)
        grade = Grade.objects.get(student=self.student)
        self.assertEqual((grade.lesson_id, grade.value), (self.l1.pk, '11'))
    def test_only_ready_integer_marks_and_explicit_context(self):
        for changes in ({'value':'8.5'},{'value':'В'},{'value':0},{'grading_scale':100},{'status':'draft'},{'approved_by_teacher':False},{'class_id':8},{'subject_id':4},{'student_id':99}):
            row=self.row();row.update(changes)
            self.assertEqual(self.pull(row).counts['errors'],1,changes)
        self.assertEqual(Grade.objects.count(),0)
    def test_buttons_separate_sources_and_get_has_no_import(self):
        url=reverse('portal:journal_detail',kwargs={'journal_id':self.journal.pk})
        with patch('apps.portal.views_integrations.fetch_grade_payload',return_value=[self.row()]) as remote:
            page=self.client.get(url,{'month':'2026-09'})
            self.assertContains(page,'Синхронізувати з тестами');self.assertContains(page,'Синхронізувати із завданнями')
            remote.assert_not_called();self.assertFalse(Grade.objects.exists())
            url=reverse('portal:pull_source_grades',kwargs={'journal_id':self.journal.pk,'source':'schoolwork'})
            self.client.post(url,{'date_from':'2026-09-01','date_to':'2026-09-30'});remote.assert_not_called()
            url=reverse('portal:pull_source_grades',kwargs={'journal_id':self.journal.pk,'source':'schooltest'})
            self.assertEqual(self.client.get(url).status_code,405)
            self.client.post(url,{'date_from':'2026-09-01','date_to':'2026-09-30'});self.assertEqual(remote.call_count,1)
            self.assertEqual(Grade.objects.get().value,'8')
    def test_source_failure_and_access(self):
        url=reverse('portal:pull_source_grades',kwargs={'journal_id':self.journal.pk,'source':'schooltest'})
        with patch('apps.portal.views_integrations.fetch_grade_payload',side_effect=ExternalAPIError('Джерело недоступне')):
            self.assertEqual(self.client.post(url,{'date_from':'2026-09-01','date_to':'2026-09-30'}).status_code,302)
        self.assertFalse(Grade.objects.exists())
        self.client.logout();self.assertEqual(self.client.post(url).status_code,302)
    def test_roster_local_copy_and_permissions(self):
        with override_settings(ROSTER_SCHOOL_ID=self.school.pk,ROSTER_YEAR_ID=self.year.pk,ROSTER_SYNC_TOKEN='synthetic-roster',ROSTER_PEERS=[]):
            operate(lambda engine,store:engine.share('class',self.group.pk))
            url=reverse('portal:roster_sync_api')
            self.assertEqual(self.client.get(url).status_code,401)
            payload=self.client.get(url,HTTP_AUTHORIZATION='Bearer synthetic-roster').json()
            self.assertEqual(payload['schema_version'],2);self.assertEqual(len(payload['records']),3)
            self.assertEqual(self.client.get(reverse('portal:roster_sync')).status_code,200)
            cycle();self.assertFalse(Grade.objects.exists())

    def test_students_who_completed_test_on_different_dates_attached_to_same_lesson(self):
        GradeStudentMapping.objects.create(connection=self.connection, external_id='42', student=self.empty_student)
        row1 = self.row(id='schooltest:session:10:student:41', student_id=41, date='2026-09-05', value='10')
        row2 = self.row(id='schooltest:session:10:student:42', student_id=42, date='2026-09-06', value='11', attempt_id=2)
        log = import_grade_records(self.connection, [row1, row2], self.teacher, self.year.start_date, self.year.end_date)
        self.assertEqual(log.counts['errors'], 0)
        self.assertEqual(log.counts['added'], 2)
        self.assertEqual(Grade.objects.filter(lesson=self.l1).count(), 2)
        self.assertEqual(Grade.objects.get(student=self.student).value, '10')
        self.assertEqual(Grade.objects.get(student=self.empty_student).value, '11')

    def test_subsequent_sync_attaches_to_session_lesson(self):
        GradeStudentMapping.objects.create(connection=self.connection, external_id='42', student=self.empty_student)
        row1 = self.row(id='schooltest:session:11:student:41', student_id=41, date='2026-09-05', value='9')
        log1 = import_grade_records(self.connection, [row1], self.teacher, self.year.start_date, self.year.end_date)
        self.assertEqual(log1.counts['added'], 1)

        # Later, student 2 finishes on 2026-09-08 (no lesson)
        row2 = self.row(id='schooltest:session:11:student:42', student_id=42, date='2026-09-08', value='12', attempt_id=2)
        log2 = import_grade_records(self.connection, [row2], self.teacher, self.year.start_date, self.year.end_date)
        self.assertEqual(log2.counts['errors'], 0)
        self.assertEqual(log2.counts['added'], 1)
        self.assertEqual(Grade.objects.filter(lesson=self.l1).count(), 2)

    def test_reversed_order_students_attach_to_session_lesson(self):
        GradeStudentMapping.objects.create(connection=self.connection, external_id='42', student=self.empty_student)
        # row2 (finished on 2026-09-07, non-lesson day) comes BEFORE row1 (lesson day 2026-09-05)
        row2 = self.row(id='schooltest:session:12:student:42', student_id=42, date='2026-09-07', value='10', attempt_id=2)
        row1 = self.row(id='schooltest:session:12:student:41', student_id=41, date='2026-09-05', value='8')
        log = import_grade_records(self.connection, [row2, row1], self.teacher, self.year.start_date, self.year.end_date)
        self.assertEqual(log.counts['errors'], 0)
        self.assertEqual(log.counts['added'], 2)
        self.assertEqual(Grade.objects.filter(lesson=self.l1).count(), 2)

    def test_equal_name_without_confirmed_id_stays_outside_class(self):
        row = self.row(id='schooltest:unmapped:99', student_id=None, student_key='unmapped:99',
                       student_name=self.student.get_full_name_ukr(), value='10', date='2026-09-05', attempt_id=99)
        log = import_grade_records(self.connection, [row], self.teacher, self.year.start_date, self.year.end_date)
        self.assertEqual(log.counts['errors'], 0)
        self.assertEqual(log.counts['added'], 1)
        self.assertFalse(Grade.objects.filter(student=self.student).exists())
        self.assertFalse(self.connection.student_mappings.filter(external_id='unmapped:99').exists())
        self.assertIsNone(ExtraStudent.objects.get(external_key='unmapped:99').matched_student_id)
        self.assertEqual(log.counts['outside'], 1)

    def test_topic_matching_is_disabled_by_default_and_works_when_enabled(self):
        # Lesson l2 is on 2026-10-09 with topic 'Тема B'.
        # Students complete test on Saturday 2026-10-10 with title containing 'Тема B'.
        GradeStudentMapping.objects.create(connection=self.connection, external_id='42', student=self.empty_student)
        row = self.row(id='schooltest:session:15:student:42', student_id=42, date='2026-10-10',
                       title='Контрольний тест: Тема B', value='11', work_id=55)
        self.assertFalse(self.connection.match_lesson_by_topic)
        log = import_grade_records(self.connection, [row], self.teacher, self.year.start_date, self.year.end_date)
        self.assertEqual(log.counts['errors'], 1)
        self.assertIn('Шукати урок за назвою роботи', log.errors[0]['message'])
        self.assertFalse(Grade.objects.filter(student=self.empty_student).exists())

        self.connection.match_lesson_by_topic = True
        self.connection.save(update_fields=['match_lesson_by_topic'])
        log = import_grade_records(self.connection, [row], self.teacher, self.year.start_date, self.year.end_date)
        self.assertEqual(log.counts['errors'], 0)
        self.assertEqual(Grade.objects.filter(lesson=self.l2).count(), 1)
        self.assertEqual(Grade.objects.get(student=self.empty_student).value, '11')

    def test_topic_matching_prefers_nearest_lesson_within_two_weeks(self):
        near = Lesson.objects.create(journal=self.journal, date=dt.date(2026, 10, 9),
                                     lesson_number=2, topic='Контрольна')
        Lesson.objects.create(journal=self.journal, date=dt.date(2027, 2, 15),
                              lesson_number=2, topic='Контрольна')
        row = self.row(id='schooltest:session:80:student:41', date='2026-10-10',
                       title='Контрольна робота', work_id=80)
        self.connection.match_lesson_by_topic = True
        self.connection.save(update_fields=['match_lesson_by_topic'])
        log = self.pull(row)
        self.assertEqual(log.counts['errors'], 0)
        self.assertEqual(Grade.objects.get().lesson_id, near.pk)

    def test_topic_matching_rejects_equally_close_lessons(self):
        Lesson.objects.create(journal=self.journal, date=dt.date(2026, 10, 9),
                              lesson_number=2, topic='Контрольна')
        Lesson.objects.create(journal=self.journal, date=dt.date(2026, 10, 11),
                              lesson_number=2, topic='Контрольна')
        row = self.row(id='schooltest:session:81:student:41', date='2026-10-10',
                       title='Контрольна робота', work_id=81)
        self.connection.match_lesson_by_topic = True
        self.connection.save(update_fields=['match_lesson_by_topic'])
        log = self.pull(row)
        self.assertEqual(log.counts['errors'], 1)
        self.assertIn('Кілька уроків', log.errors[0]['message'])
        self.assertFalse(Grade.objects.filter(student=self.student).exists())

    def test_topic_matching_ignores_lesson_beyond_two_weeks(self):
        Lesson.objects.create(journal=self.journal, date=dt.date(2026, 10, 25),
                              lesson_number=2, topic='Пізня контрольна')
        row = self.row(id='schooltest:session:82:student:41', date='2026-10-10',
                       title='Пізня контрольна робота', work_id=82)
        self.connection.match_lesson_by_topic = True
        self.connection.save(update_fields=['match_lesson_by_topic'])
        log = self.pull(row)
        self.assertEqual(log.counts['errors'], 1)
        self.assertIn('14 днів', log.errors[0]['message'])
        self.assertFalse(Grade.objects.filter(student=self.student).exists())

    def test_topic_matching_allows_lesson_on_fourteenth_day(self):
        boundary = Lesson.objects.create(journal=self.journal, date=dt.date(2026, 10, 24),
                                         lesson_number=2, topic='Межова')
        row = self.row(id='schooltest:session:83:student:41', date='2026-10-10',
                       title='Межова робота', work_id=83)
        self.connection.match_lesson_by_topic = True
        self.connection.save(update_fields=['match_lesson_by_topic'])
        log = self.pull(row)
        self.assertEqual(log.counts['errors'], 0)
        self.assertEqual(Grade.objects.get().lesson_id, boundary.pk)

    def test_topic_matching_allows_near_lesson_outside_selected_pull_period(self):
        lesson = Lesson.objects.create(journal=self.journal, date=dt.date(2026, 10, 13),
                                       lesson_number=2, topic='Наступна контрольна')
        row = self.row(id='schooltest:session:84:student:41', date='2026-10-10',
                       title='Наступна контрольна робота', work_id=84)
        self.connection.match_lesson_by_topic = True
        self.connection.save(update_fields=['match_lesson_by_topic'])
        log = import_grade_records(self.connection, [row], self.teacher,
                                   self.year.start_date, dt.date(2026, 10, 10))
        self.assertEqual(log.counts['errors'], 0)
        self.assertEqual(Grade.objects.get().lesson_id, lesson.pk)

    def test_late_attempt_keeps_session_lesson_when_completion_date_has_another_lesson(self):
        GradeStudentMapping.objects.create(connection=self.connection, external_id='42', student=self.empty_student)
        self.pull(self.row(id='schooltest:session:70:student:41', date=self.l1.date.isoformat()))
        log = self.pull(self.row(id='schooltest:session:70:student:42', student_id=42,
            date=self.l2.date.isoformat(), attempt_id=2))
        self.assertEqual(log.counts['errors'], 0)
        self.assertEqual(Grade.objects.get(student=self.empty_student).lesson_id, self.l1.pk)

    def test_session_batch_is_independent_of_order_when_both_dates_have_lessons(self):
        GradeStudentMapping.objects.create(connection=self.connection, external_id='42', student=self.empty_student)
        rows = [self.row(id='schooltest:session:70:student:42', student_id=42,
                    date=self.l2.date.isoformat(), attempt_id=2),
                self.row(id='schooltest:session:70:student:41', date=self.l1.date.isoformat())]
        log = import_grade_records(self.connection, rows, self.teacher, self.year.start_date, self.year.end_date)
        self.assertEqual(log.counts['errors'], 0)
        self.assertEqual(Grade.objects.filter(lesson=self.l1).count(), 2)

    def test_reused_test_does_not_take_a_lesson_from_another_session(self):
        GradeStudentMapping.objects.create(connection=self.connection, external_id='42', student=self.empty_student)
        self.pull(self.row(id='schooltest:session:70:student:41', date=self.l1.date.isoformat()))
        log = self.pull(self.row(id='schooltest:session:71:student:42', student_id=42,
            date='2026-09-08', attempt_id=2))
        self.assertEqual(log.counts['errors'], 1)
        self.assertFalse(Grade.objects.filter(student=self.empty_student).exists())

    def test_separate_pupil_session_uses_its_own_journal_and_original_date(self):
        from apps.journals.services.extra_students import keep_separate
        extra = ExtraStudent.objects.create(connection=self.connection, external_key='42',
            name='Окремий Учень', is_separate=True)
        keep_separate(extra, self.teacher)
        extra.refresh_from_db()
        for completion_date in ('2026-09-08', self.l2.date.isoformat()):
            with self.subTest(completion_date=completion_date):
                Grade.objects.all().delete()
                ExternalGrade.objects.all().delete()
                self.connection.inbox_results.all().delete()
                rows = [self.row(id='schooltest:session:70:student:41', date=self.l1.date.isoformat()),
                        self.row(id='schooltest:session:70:student:42', student_id=42,
                            date=completion_date, attempt_id=2)]
                log = import_grade_records(self.connection, rows, self.teacher, self.year.start_date, self.year.end_date)
                self.assertEqual(log.counts['errors'], 0)
                lesson = Grade.objects.get(student=extra.separate_student).lesson
                self.assertEqual(lesson.journal_id, extra.separate_journal_id)
                self.assertEqual(lesson.date, self.l1.date)

    def test_explicit_separate_pupil_is_not_mapped_to_a_namesake_in_the_class(self):
        from apps.journals.services.extra_students import keep_separate
        extra = ExtraStudent.objects.create(connection=self.connection, external_key='42',
            name=self.student.get_full_name_ukr(), is_separate=True)
        keep_separate(extra, self.teacher)
        log = self.pull(self.row(id='schooltest:session:70:student:42', student_id=42,
            student_name=self.student.get_full_name_ukr()))
        self.assertEqual(log.counts['errors'], 0)
        self.assertFalse(GradeStudentMapping.objects.filter(connection=self.connection, external_id='42').exists())


