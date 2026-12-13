# Аудит структури nz.ua, підписів стовпчиків і посилань журналу (1.4.12) — 2026-12-13

## Що перевірено

1. Створено автономний парсер структури `nz.ua` ([scripts/nz_structure_parser.py](../../scripts/nz_structure_parser.py)) для порівняння DOM-структури сторінок журналу `nz.ua` (заголовки `table.point-table`, підписи стовпчиків, `#mark-select`, `.homework`, модальні форми, маршрути) з локальним проєктом без зчитування персональних даних учнів або оцінок.
2. Проведено аудит шаблонів, URL-маршрутів та JavaScript-посилань локального журналу ([apps/portal/urls.py](../../apps/portal/urls.py), [templates/portal/](../../templates/portal/), [static/js/](../../static/js/)) та перевірку доступності публічних сторінок робочого сервера `http://192.168.1.13:8085`.

## Виправлені помилки та розбіжності

1. **Підписи стовпчиків `nz.ua` у парсері та сітці журналу:**
   - У `apps/journals/services/nz_service.py` `_column_type()` тепер розпізнає бейджі та скорочення `nz.ua`: `pt-sem-head` / `С/р` → `QUIZ`, `pt-kr-head` / `К/р` → `TEST`, `pt-tr-head` / `pt-tr` / `Тем` → `THEMATIC` (або `THEMATIC_NUSH`), `П/р` → `PRACTICAL`, `Лаб` → `LAB`, `Залік` → `EXAM`.
   - До моделі `Lesson` додано адитивну міграцію `0024_lesson_column_label_lesson_nus_index` (`column_label`, `nus_index`) і хелпери `get_column_caption()` / `get_column_badge_class()`.
   - У `templates/portal/journal/detail.html` та `apps/importers/services/pdf_service.py` відображаються підписи для всіх типів колонок (включно з `LAB` → `Лаб`, `EXAM` → `Залік`, `QUIZ` → `СР`, `PRACTICAL` → `ПР`), імпортовані підписи `column_label` та підказки `nus_index`. У формах створення/редагування уроку додано необов’язкове поле `column_label`.
2. **Повна підтримка позначки `√` (`mark_id=31`) та швидкого вибору `nz.ua`:**
   - Додано `√` у `SPECIAL_GRADE_VALUES`, `MARK_MAP_TO_NZ` та `MARK_MAP_FROM_NZ`, а також розширено `#journalQuickPicker` у `detail.html` позначками `ВИВЧ`, `П`, `С`, `Д`, `В`, `Н/О`, `ЗАУВ`, `П/П`, `К`, `√`.
3. **Помилка `NoReverseMatch` при експорті учнів у кабінеті адміністратора:**
   - Додано маршрут `portal:export_class_students` (`admin-portal/students/export/`) у `apps/portal/urls.py`, оновлено `templates/portal/superadmin/students.html` і обмежено доступ адміністратора школи його школою в `apps/portal/views_import_export.py` (також виправлено гілку `import_students_view` без `journal_id`).
4. **Зламана кнопка «Виправити клас» у Центрі API:**
   - У `templates/portal/journal/integrations.html` виправлено звернення з неіснуючого `editConnection_<id>` на `connectionCard_<id>` з розкриттям `editSection_<id>`.
5. **Узгодження посилань експорту та індикатора входу:**
   - У меню «Файли та експорт» (`detail.html`) посилання на XLSX/PDF зберігають вибраний `?semester_id=...`.
   - У `static/js/site.js` та `templates/accounts/login.html` додано підтримку `data-busy-label`, щоб форми входу показували «Вхід у журнал…» / «Перевірка акаунта nz.ua…» замість «Збереження…».

## Перевірки

- `manage.py check --settings=config.test_settings` — OK.
- `manage.py makemigrations --check --dry-run --settings=config.test_settings` — `No changes detected`.
- `manage.py test tests.test_nz_columns_and_links --settings=config.test_settings --noinput` — 6/6 OK.
- `manage.py test tests.test_central_connections --settings=config.test_settings --noinput` — 11/11 OK.
- Повний прогін `manage.py test tests school_sync.tests --settings=config.test_settings --noinput` — **737 тестів: 730 OK, 5 skipped, 2 очікувані Windows POSIX-перевірки прав** (`test_snapshot_archives.test_restore_source_is_readable_by_container_under_private_maintenance_umask`, `school_sync.test_network_inventory.test_atomic_inventory_contains_only_addresses_and_time`).
