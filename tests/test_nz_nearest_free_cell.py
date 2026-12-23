"""Tests for optional nearest-free-cell placement when uploading grades to nz.ua."""
import datetime as dt
import json
from unittest.mock import MagicMock, patch

from django.test import TestCase
from django.urls import reverse

from apps.accounts.models import User
from apps.curriculum.models import (
    AcademicYear,
    ClassEnrollment,
    Semester,
    Student,
    StudentClass,
    Subject,
)
from apps.journals.models import (
    Attendance,
    Grade,
    Journal,
    Lesson,
    LessonType,
    NZAccount,
    NZSyncLog,
)
from apps.journals.services.nz_service import NZAuthError, NZService, NZServiceError
from apps.schools.models import School


class NZNearestFreeCellTests(TestCase):
    def setUp(self):
        self.school = School.objects.create(name='Школа перевірки вільних клітинок')
        self.teacher = User.objects.create_user(
            username='nearest_teacher',
            password='synthetic-password',
            role=User.Role.TEACHER,
            school=self.school,
        )
        self.year = AcademicYear.objects.create(
            school=self.school,
            name='2026/2027',
            start_date=dt.date(2026, 9, 1),
            end_date=dt.date(2027, 6, 30),
        )
        self.sem1 = Semester.objects.create(
            academic_year=self.year,
            number=1,
            name='I семестр',
            start_date=dt.date(2026, 9, 1),
            end_date=dt.date(2026, 12, 31),
        )
        self.sem2 = Semester.objects.create(
            academic_year=self.year,
            number=2,
            name='II семестр',
            start_date=dt.date(2027, 1, 1),
            end_date=dt.date(2027, 6, 30),
        )
        self.group = StudentClass.objects.create(
            school=self.school, academic_year=self.year, name='7-А'
        )
        self.subject = Subject.objects.create(school=self.school, name='Інформатика')
        self.journal = Journal.objects.create(
            school=self.school,
            academic_year=self.year,
            student_class=self.group,
            subject=self.subject,
            teacher=self.teacher,
            nz_journal_id='9001',
        )
        self.student = Student.objects.create(
            school=self.school,
            first_name='Марія',
            last_name='Тестова',
            nz_student_id='st-1',
        )
        ClassEnrollment.objects.create(
            student=self.student, student_class=self.group, is_active=True
        )
        self.account = NZAccount.objects.create(
            user=self.teacher,
            login='synthetic-nz',
            phpsessid='synthetic-sess',
            is_active=True,
        )
        self.l1 = Lesson.objects.create(
            journal=self.journal, semester=self.sem1, date=dt.date(2026, 9, 1),
            lesson_number=1, topic='Урок 1', nz_schedule_id='sch-1', is_synced_to_nz=True,
        )
        self.l2 = Lesson.objects.create(
            journal=self.journal, semester=self.sem1, date=dt.date(2026, 9, 3),
            lesson_number=1, topic='Урок 2', nz_schedule_id='sch-2', is_synced_to_nz=True,
        )
        self.l3 = Lesson.objects.create(
            journal=self.journal, semester=self.sem1, date=dt.date(2026, 9, 5),
            lesson_number=1, topic='Урок 3', nz_schedule_id='sch-3', is_synced_to_nz=True,
        )
        self.l4 = Lesson.objects.create(
            journal=self.journal, semester=self.sem1, date=dt.date(2026, 9, 8),
            lesson_number=1, topic='Урок 4', nz_schedule_id='sch-4', is_synced_to_nz=True,
        )
        self.client.force_login(self.teacher)

    def _snapshot(self, marks=None, extra_lessons=None):
        lessons = [
            {'nz_schedule_id': lesson.nz_schedule_id, 'date': lesson.date, 'lesson_number': lesson.lesson_number}
            for lesson in [self.l1, self.l2, self.l3, self.l4] + list(extra_lessons or [])
        ]
        return {
            'nz_journal_id': self.journal.nz_journal_id,
            'students': [{'nz_student_id': self.student.nz_student_id, 'name': 'Тестова Марія'}],
            'lessons': lessons,
            'marks': list(marks or []),
            'base_year': 2026,
            'buzzers': {},
        }

    def _ok_mark_response(self, value, mark_id=None):
        if mark_id is None:
            mark_id = NZService.MARK_MAP_TO_NZ[value]
        return MagicMock(
            status_code=200,
            url='https://nz.ua/journal/set-mark',
            text=json.dumps({'markId': mark_id, 'markValue': value, 'comment': ''}),
        )

    def _preview_token(self):
        url = reverse('portal:nz_sync_preview', kwargs={'journal_id': self.journal.pk})
        return self.client.get(url, {'format': 'json'}).json()['preview_token']

    def test_modal_renders_unchecked_nearest_free_cell_option(self):
        Grade.objects.create(lesson=self.l2, student=self.student, value='10')
        url = reverse('portal:nz_sync_preview', kwargs={'journal_id': self.journal.pk})
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'id="nzNearestFreeCellCheckbox"')
        self.assertContains(response, 'Ставити в найближчу вільну клітинку, якщо зайнято')
        self.assertNotContains(response, 'id="nzNearestFreeCellCheckbox" name="use_nearest_free_cell" value="1" checked')

    def test_default_upload_does_not_check_occupancy_or_relocate(self):
        grade = Grade.objects.create(lesson=self.l2, student=self.student, value='10')
        service = NZService()
        service.csrf_token = 'synthetic-csrf'
        with patch.object(service, 'fetch_journal_data') as fetch, \
                patch.object(service.session, 'post', return_value=self._ok_mark_response('10')) as post, \
                patch('apps.journals.services.nz_service.time.sleep'):
            log = service.push_journal_changes(self.journal, user=self.teacher)
        fetch.assert_not_called()
        post.assert_called_once()
        self.assertEqual(post.call_args.kwargs['data']['schedule'], 'sch-2')
        self.assertEqual(log.details['use_nearest_free_cell'], False)
        self.assertEqual(log.details['relocated_count'], 0)
        grade.refresh_from_db()
        self.assertTrue(grade.is_synced_to_nz)

    def test_occupied_by_grade_relocates_to_nearest_free_cell_and_prefers_later_on_tie(self):
        # l2 (Sep 3) occupied on nz.ua by '8'. l1 (Sep 1, -2d) and l3 (Sep 5, +2d) are both free -> picks l3.
        grade = Grade.objects.create(lesson=self.l2, student=self.student, value='10', comment='Тест')
        service = NZService()
        service.csrf_token = 'synthetic-csrf'
        snapshot = self._snapshot(marks=[
            {'nz_student_id': 'st-1', 'nz_schedule_id': 'sch-2', 'value': '8', 'mark_id': 13},
        ])
        with patch.object(service, 'fetch_journal_data', return_value=snapshot) as fetch, \
                patch.object(service.session, 'post', return_value=self._ok_mark_response('10')) as post, \
                patch('apps.journals.services.nz_service.time.sleep'):
            log = service.push_journal_changes(
                self.journal, user=self.teacher, use_nearest_free_cell=True
            )
        fetch.assert_called_once_with('9001', '', include_schedule_details=False)
        self.assertEqual(post.call_args.kwargs['data']['schedule'], 'sch-3')
        self.assertEqual(post.call_args.kwargs['data']['mark'], 15)
        self.assertEqual(post.call_args.kwargs['data']['comment'], 'Тест')
        self.assertEqual(log.status, NZSyncLog.Status.SUCCESS)
        self.assertEqual(log.details['use_nearest_free_cell'], True)
        self.assertEqual(log.details['relocated_count'], 1)
        self.assertTrue(log.details['items'][0]['relocated'])
        self.assertEqual(log.details['items'][0]['original_date'], '03.09.2026')
        self.assertEqual(log.details['items'][0]['target_date'], '05.09.2026')

        # Local source grade restored to remote '8' and marked synced; target cell holds '10' synced.
        source_grade = Grade.objects.get(lesson=self.l2, student=self.student)
        self.assertEqual(source_grade.value, '8')
        self.assertEqual(source_grade.nz_last_synced_value, '8')
        self.assertTrue(source_grade.is_synced_to_nz)
        self.assertEqual(source_grade.comment, '')

        target_grade = Grade.objects.get(lesson=self.l3, student=self.student)
        self.assertEqual(target_grade.value, '10')
        self.assertEqual(target_grade.nz_last_synced_value, '10')
        self.assertEqual(target_grade.comment, 'Тест')
        self.assertTrue(target_grade.is_synced_to_nz)
        self.assertEqual(target_grade.pk != grade.pk, True)

    def test_occupied_by_attendance_relocates_grade_and_preserves_remote_absence(self):
        Grade.objects.create(lesson=self.l2, student=self.student, value='11')
        service = NZService()
        service.csrf_token = 'synthetic-csrf'
        snapshot = self._snapshot(marks=[
            {'nz_student_id': 'st-1', 'nz_schedule_id': 'sch-2', 'value': '', 'mark_id': 23},  # ХВ
        ])
        with patch.object(service, 'fetch_journal_data', return_value=snapshot), \
                patch.object(service.session, 'post', return_value=self._ok_mark_response('11')) as post, \
                patch('apps.journals.services.nz_service.time.sleep'):
            log = service.push_journal_changes(
                self.journal, user=self.teacher, use_nearest_free_cell=True
            )
        self.assertEqual(post.call_args.kwargs['data']['schedule'], 'sch-3')
        self.assertEqual(log.details['relocated_count'], 1)
        source_grade = Grade.objects.get(lesson=self.l2, student=self.student)
        self.assertEqual(source_grade.value, '')
        self.assertTrue(source_grade.is_synced_to_nz)
        source_att = Attendance.objects.get(lesson=self.l2, student=self.student)
        self.assertEqual(source_att.status, Attendance.Status.ABSENT_EXCUSED)
        self.assertTrue(source_att.is_synced_to_nz)
        target_grade = Grade.objects.get(lesson=self.l3, student=self.student)
        self.assertEqual(target_grade.value, '11')
        self.assertTrue(target_grade.is_synced_to_nz)

    def test_same_value_or_alias_does_not_relocate(self):
        Grade.objects.create(lesson=self.l2, student=self.student, value='НЕЗАР')
        service = NZService()
        service.csrf_token = 'synthetic-csrf'
        snapshot = self._snapshot(marks=[
            {'nz_student_id': 'st-1', 'nz_schedule_id': 'sch-2', 'value': 'Н/З', 'mark_id': 33},
        ])
        with patch.object(service, 'fetch_journal_data', return_value=snapshot), \
                patch.object(service.session, 'post', return_value=self._ok_mark_response('Н/З', 33)) as post, \
                patch('apps.journals.services.nz_service.time.sleep'):
            log = service.push_journal_changes(
                self.journal, user=self.teacher, use_nearest_free_cell=True
            )
        self.assertEqual(post.call_args.kwargs['data']['schedule'], 'sch-2')
        self.assertEqual(log.details['relocated_count'], 0)
        self.assertFalse(Grade.objects.filter(lesson=self.l3, student=self.student).exists())

    def test_multiple_occupied_grades_in_batch_use_distinct_free_cells(self):
        # l1 and l2 both occupied on nz.ua; l3 and l4 free -> first gets l3, second gets l4.
        Grade.objects.create(lesson=self.l1, student=self.student, value='9')
        Grade.objects.create(lesson=self.l2, student=self.student, value='12')
        service = NZService()
        service.csrf_token = 'synthetic-csrf'
        snapshot = self._snapshot(marks=[
            {'nz_student_id': 'st-1', 'nz_schedule_id': 'sch-1', 'value': '7', 'mark_id': 12},
            {'nz_student_id': 'st-1', 'nz_schedule_id': 'sch-2', 'value': '8', 'mark_id': 13},
        ])
        responses = [self._ok_mark_response('9'), self._ok_mark_response('12')]
        with patch.object(service, 'fetch_journal_data', return_value=snapshot), \
                patch.object(service.session, 'post', side_effect=responses) as post, \
                patch('apps.journals.services.nz_service.time.sleep'):
            log = service.push_journal_changes(
                self.journal, user=self.teacher, use_nearest_free_cell=True
            )
        schedules = [call.kwargs['data']['schedule'] for call in post.call_args_list]
        self.assertEqual(schedules, ['sch-3', 'sch-4'])
        self.assertEqual(log.details['relocated_count'], 2)
        self.assertEqual(Grade.objects.get(lesson=self.l3, student=self.student).value, '9')
        self.assertEqual(Grade.objects.get(lesson=self.l4, student=self.student).value, '12')

    def test_skips_locally_occupied_summary_and_other_semester_lessons(self):
        # l2 occupied on nz.ua; l1 has local unapproved AI grade; l3 has local attendance; l4 is THEMATIC;
        # l5 is in sem2. None of them may be chosen!
        thematic = Lesson.objects.create(
            journal=self.journal, semester=self.sem1, date=dt.date(2026, 9, 6),
            lesson_number=1, lesson_type=LessonType.THEMATIC, nz_schedule_id='sch-them', is_synced_to_nz=True,
        )
        sem2_lesson = Lesson.objects.create(
            journal=self.journal, semester=self.sem2, date=dt.date(2027, 1, 12),
            lesson_number=1, nz_schedule_id='sch-sem2', is_synced_to_nz=True,
        )
        self.l4.lesson_type = LessonType.THEMATIC
        self.l4.save(update_fields=['lesson_type'])
        Grade.objects.create(lesson=self.l1, student=self.student, value='6', is_approved=False)
        Attendance.objects.create(
            lesson=self.l3, student=self.student, status=Attendance.Status.ABSENT_UNEXCUSED,
            is_synced_to_nz=True, nz_last_synced_status=Attendance.Status.ABSENT_UNEXCUSED,
        )
        source = Grade.objects.create(lesson=self.l2, student=self.student, value='10')

        service = NZService()
        service.csrf_token = 'synthetic-csrf'
        snapshot = self._snapshot(
            marks=[{'nz_student_id': 'st-1', 'nz_schedule_id': 'sch-2', 'value': '8', 'mark_id': 13}],
            extra_lessons=[thematic, sem2_lesson],
        )
        with patch.object(service, 'fetch_journal_data', return_value=snapshot), \
                patch.object(service.session, 'post') as post, \
                patch('apps.journals.services.nz_service.time.sleep'):
            log = service.push_journal_changes(
                self.journal, user=self.teacher, use_nearest_free_cell=True
            )
        post.assert_not_called()
        self.assertEqual(log.status, NZSyncLog.Status.FAILED)
        self.assertEqual(log.error_count, 1)
        self.assertIn('вільної найближчої клітинки', log.details['items'][0]['error'])
        source.refresh_from_db()
        self.assertFalse(source.is_synced_to_nz)

    def test_summary_grade_clear_and_attendance_never_relocate(self):
        thematic = Lesson.objects.create(
            journal=self.journal, semester=self.sem1, date=dt.date(2026, 9, 6),
            lesson_number=1, lesson_type=LessonType.THEMATIC, nz_schedule_id='sch-them', is_synced_to_nz=True,
        )
        Grade.objects.create(lesson=thematic, student=self.student, value='10')
        Grade.objects.create(lesson=self.l1, student=self.student, value='', nz_last_synced_value='8')
        Attendance.objects.create(lesson=self.l2, student=self.student, status=Attendance.Status.ABSENT_UNEXCUSED)

        service = NZService()
        service.csrf_token = 'synthetic-csrf'
        snapshot = self._snapshot(
            marks=[
                {'nz_student_id': 'st-1', 'nz_schedule_id': 'sch-them', 'value': '9', 'mark_id': 14},
                {'nz_student_id': 'st-1', 'nz_schedule_id': 'sch-1', 'value': '8', 'mark_id': 13},
                {'nz_student_id': 'st-1', 'nz_schedule_id': 'sch-2', 'value': '7', 'mark_id': 12},
            ],
            extra_lessons=[thematic],
        )
        responses = [
            self._ok_mark_response('', 0),
            self._ok_mark_response('Н', 1),
            self._ok_mark_response('10', 15),
        ]
        with patch.object(service, 'fetch_journal_data', return_value=snapshot), \
                patch.object(service.session, 'post', side_effect=responses) as post, \
                patch('apps.journals.services.nz_service.time.sleep'):
            log = service.push_journal_changes(
                self.journal, user=self.teacher, use_nearest_free_cell=True
            )
        schedules = {call.kwargs['data']['schedule'] for call in post.call_args_list}
        self.assertEqual(schedules, {'sch-them', 'sch-1', 'sch-2'})
        self.assertEqual(log.details['relocated_count'], 0)
        self.assertFalse(Grade.objects.filter(lesson=self.l3, student=self.student).exists())
        self.assertFalse(Grade.objects.filter(lesson=self.l4, student=self.student).exists())

    def test_missing_remote_lesson_or_fetch_error_blocks_writes(self):
        Grade.objects.create(lesson=self.l2, student=self.student, value='10')
        service = NZService()
        service.csrf_token = 'synthetic-csrf'

        bad_snapshot = self._snapshot()
        bad_snapshot['lessons'] = [l for l in bad_snapshot['lessons'] if l['nz_schedule_id'] != 'sch-2']
        with patch.object(service, 'fetch_journal_data', return_value=bad_snapshot), \
                patch.object(service.session, 'post') as post:
            log = service.push_journal_changes(
                self.journal, user=self.teacher, use_nearest_free_cell=True
            )
        post.assert_not_called()
        self.assertEqual(log.error_count, 1)

        with patch.object(service, 'fetch_journal_data', side_effect=NZAuthError('expired')), \
                patch.object(service.session, 'post') as post, \
                self.assertRaises(NZAuthError):
            service.push_journal_changes(self.journal, user=self.teacher, use_nearest_free_cell=True)
        post.assert_not_called()

        with patch.object(service, 'fetch_journal_data', side_effect=NZServiceError('down')), \
                patch.object(service.session, 'post') as post, \
                self.assertRaises(NZServiceError):
            service.push_journal_changes(self.journal, user=self.teacher, use_nearest_free_cell=True)
        post.assert_not_called()

    def test_dry_run_with_nearest_free_cell_makes_no_network_calls(self):
        grade = Grade.objects.create(lesson=self.l2, student=self.student, value='10')
        service = NZService()
        with patch('requests.sessions.Session.request', side_effect=AssertionError('No network in dry_run')):
            log = service.push_journal_changes(
                self.journal, user=self.teacher, dry_run=True, use_nearest_free_cell=True
            )
        self.assertEqual(log.status, NZSyncLog.Status.SUCCESS)
        self.assertTrue(log.details['dry_run'])
        self.assertTrue(log.details['use_nearest_free_cell'])
        self.assertIn('найближчу вільну клітинку', log.details['items'][0]['message'])
        grade.refresh_from_db()
        self.assertFalse(grade.is_synced_to_nz)

    def test_execute_view_and_history_report_relocation(self):
        Grade.objects.create(lesson=self.l2, student=self.student, value='9')
        token = self._preview_token()
        service = NZService()
        service.csrf_token = 'synthetic-csrf'
        snapshot = self._snapshot(marks=[
            {'nz_student_id': 'st-1', 'nz_schedule_id': 'sch-2', 'value': '7', 'mark_id': 12},
        ])
        with patch.object(NZService, 'from_account', return_value=service), \
                patch.object(service, 'fetch_journal_data', return_value=snapshot), \
                patch.object(service.session, 'post', return_value=self._ok_mark_response('9')), \
                patch('apps.journals.services.nz_service.time.sleep'):
            resp = self.client.post(
                reverse('portal:nz_sync_execute', kwargs={'journal_id': self.journal.pk}),
                {'preview_token': token, 'use_nearest_free_cell': '1'},
            )
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertTrue(data['use_nearest_free_cell'])
        self.assertEqual(data['relocated_count'], 1)
        self.assertIn('Перенесено у найближчу вільну клітинку: 1.', data['message'])

        history = self.client.get(
            reverse('portal:nz_sync_history', kwargs={'journal_id': self.journal.pk})
        )
        self.assertContains(history, 'Вільна клітинка: 1')
        self.assertContains(history, '03.09.2026 зайнято «7» → 05.09.2026')

    def test_ambiguous_response_verifies_target_cell_not_source(self):
        Grade.objects.create(lesson=self.l2, student=self.student, value='10')
        service = NZService()
        service.csrf_token = 'synthetic-csrf'
        occupied_snapshot = self._snapshot(marks=[
            {'nz_student_id': 'st-1', 'nz_schedule_id': 'sch-2', 'value': '8', 'mark_id': 13},
        ])
        after_snapshot = self._snapshot(marks=[
            {'nz_student_id': 'st-1', 'nz_schedule_id': 'sch-2', 'value': '8', 'mark_id': 13},
            {'nz_student_id': 'st-1', 'nz_schedule_id': 'sch-3', 'value': '10', 'mark_id': 15},
        ])
        ambiguous = MagicMock(status_code=200, url='https://nz.ua/journal/set-mark', text='{}')
        with patch.object(service, 'fetch_journal_data', side_effect=[occupied_snapshot, after_snapshot]) as fetch, \
                patch.object(service.session, 'post', return_value=ambiguous), \
                patch('apps.journals.services.nz_service.time.sleep'):
            log = service.push_journal_changes(
                self.journal, user=self.teacher, use_nearest_free_cell=True
            )
        self.assertEqual(fetch.call_count, 2)
        self.assertEqual(log.status, NZSyncLog.Status.SUCCESS)
        self.assertEqual(log.details['relocated_count'], 1)
        self.assertEqual(Grade.objects.get(lesson=self.l3, student=self.student).value, '10')

    def test_concurrent_edit_on_source_grade_is_preserved(self):
        source = Grade.objects.create(lesson=self.l2, student=self.student, value='10')
        service = NZService()
        service.csrf_token = 'synthetic-csrf'
        snapshot = self._snapshot(marks=[
            {'nz_student_id': 'st-1', 'nz_schedule_id': 'sch-2', 'value': '8', 'mark_id': 13},
        ])

        def concurrent_post(*args, **kwargs):
            fresh = Grade.objects.get(pk=source.pk)
            fresh.value = '12'
            fresh.save()
            return self._ok_mark_response('10')

        with patch.object(service, 'fetch_journal_data', return_value=snapshot), \
                patch.object(service.session, 'post', side_effect=concurrent_post), \
                patch('apps.journals.services.nz_service.time.sleep'):
            log = service.push_journal_changes(
                self.journal, user=self.teacher, use_nearest_free_cell=True
            )
        self.assertEqual(log.details['relocated_count'], 1)
        self.assertEqual(Grade.objects.get(lesson=self.l3, student=self.student).value, '10')
        source.refresh_from_db()
        self.assertEqual(source.value, '12')
        self.assertFalse(source.is_synced_to_nz)

    def test_fetch_journal_data_can_skip_schedule_detail_requests(self):
        service = NZService(phpsessid='synthetic-sess')
        html = """<!doctype html><html><body>
        <table class="point-table">
          <thead><tr><td></td><td class="pt-theme"></td>
            <td class="pt-point"><a href="/journal/add-edit-lesson?schedule=sch-1&amp;journal=9001">1</a><span class="pt-month">Вер.</span></td>
          </tr></thead>
          <tbody><tr><td class="pt-theme" data-student-id="st-1">Тестова Марія</td>
            <td class="pt-point"><input value="8" data-mark-id="13"></td>
          </tr></tbody>
        </table></body></html>"""
        response = MagicMock(status_code=200, url='https://nz.ua/journal/index?journal=9001', text=html)
        with patch.object(service.session, 'get', return_value=response) as get:
            data = service.fetch_journal_data('9001', include_schedule_details=False)
        get.assert_called_once()
        self.assertEqual(len(data['marks']), 1)
        self.assertEqual(data['marks'][0]['value'], '8')
