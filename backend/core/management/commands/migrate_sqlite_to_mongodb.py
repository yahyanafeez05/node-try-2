from collections import defaultdict
from pathlib import Path

from django.apps import apps
from django.conf import settings
from django.contrib.auth.models import Group, Permission
from django.contrib.contenttypes.models import ContentType
from django.core.management.base import BaseCommand, CommandError
from django.db import connections
from django.utils import timezone

from core.database import transaction


class Command(BaseCommand):
    help = 'Copy core application data and numeric IDs from SQLite to MongoDB.'

    def add_arguments(self, parser):
        parser.add_argument(
            '--source',
            required=True,
            help='Path to a backup of the authoritative SQLite database.',
        )
        parser.add_argument(
            '--dry-run',
            action='store_true',
            help='Show source record counts without writing to MongoDB.',
        )

    def handle(self, *args, **options):
        if settings.DB_ENGINE != 'mongodb':
            raise CommandError('Set DB_ENGINE=mongodb before running this command.')

        source_path = Path(options['source']).expanduser().resolve()
        if not source_path.is_file():
            raise CommandError(f'SQLite source file does not exist: {source_path}')

        source_alias = 'sqlite_migration_source'
        if source_alias in connections.databases:
            raise CommandError(f'Database alias already exists: {source_alias}')
        connections.databases[source_alias] = {
            'ENGINE': 'django.db.backends.sqlite3',
            'NAME': str(source_path),
            'ATOMIC_REQUESTS': False,
            'AUTOCOMMIT': True,
            'CONN_MAX_AGE': 0,
            'CONN_HEALTH_CHECKS': False,
            'OPTIONS': {},
            'TIME_ZONE': settings.TIME_ZONE,
            'USER': '',
            'PASSWORD': '',
            'HOST': '',
            'PORT': '',
            'TEST': {
                'CHARSET': None,
                'COLLATION': None,
                'MIGRATE': True,
                'MIRROR': None,
                'NAME': None,
            },
        }

        models = tuple(apps.get_app_config('core').get_models())
        try:
            source_connection = connections[source_alias]
            rows_by_model = {
                model: self._read_table(source_connection, model._meta.db_table)
                for model in models
            }
            m2m_data = self._read_core_many_to_many(source_connection, models)
            if options['dry_run']:
                for model, rows in rows_by_model.items():
                    for row in rows:
                        self._model_values(model, row)
                    self.stdout.write(f'{model._meta.label}: {len(rows)}')
                self._verify_source_many_to_many(rows_by_model, models, m2m_data)
                return

            existing = [
                model._meta.label
                for model in models
                if model._default_manager.using('default').exists()
            ]
            if existing or Group.objects.using('default').exists():
                found = existing + (['auth.Group'] if Group.objects.using('default').exists() else [])
                raise CommandError(
                    'MongoDB already contains application or group records. '
                    'Use a fresh, backed-up database; refusing to merge or overwrite: '
                    + ', '.join(found)
                )

            with transaction.atomic(using='default'):
                groups, permissions = self._copy_auth_records(source_connection)

                for model, rows in rows_by_model.items():
                    for row in rows:
                        values = self._model_values(model, row)
                        target_object = model(**values)
                        target_object.save_base(
                            raw=True,
                            force_insert=True,
                            using='default',
                        )
                    self.stdout.write(
                        f'Imported {model._meta.label}: {len(rows)}'
                    )

                    if model._meta.pk.get_internal_type() == 'BigIntegerField':
                        max_id = max(
                            (row[model._meta.pk.attname] for row in rows),
                            default=None,
                        )
                        if max_id is not None:
                            connections['default'].get_collection(
                                '_django_id_sequences'
                            ).update_one(
                                {'_id': model._meta.label_lower},
                                {'$max': {'value': max_id}},
                                upsert=True,
                            )

                self._restore_core_many_to_many(
                    m2m_data,
                    groups,
                    permissions,
                )
                self._verify_counts(rows_by_model)
                self._verify_core_foreign_keys(rows_by_model, models)

        finally:
            if source_alias in connections.databases:
                connections[source_alias].close()
                del connections.databases[source_alias]

    def _read_table(self, connection, table):
        quoted_table = connection.ops.quote_name(table)
        with connection.cursor() as cursor:
            cursor.execute(f'SELECT * FROM {quoted_table}')
            columns = [column[0] for column in cursor.description]
            return [dict(zip(columns, row)) for row in cursor.fetchall()]

    def _model_values(self, model, row):
        values = {}
        expected_columns = set()
        for field in model._meta.concrete_fields:
            source_column = field.attname if field.primary_key else field.column
            expected_columns.add(source_column)
            if source_column not in row:
                raise CommandError(
                    f'SQLite table {model._meta.db_table} is missing '
                    f'column {source_column}.'
                )
            value = row[source_column]
            if value is not None:
                value = field.to_python(value)
                if (
                    field.get_internal_type() == 'DateTimeField'
                    and settings.USE_TZ
                    and timezone.is_naive(value)
                ):
                    value = timezone.make_aware(value)
            values[field.attname] = value

        unexpected_columns = set(row) - expected_columns
        if unexpected_columns:
            raise CommandError(
                f'SQLite table {model._meta.db_table} has columns not represented '
                f'by the current model: {", ".join(sorted(unexpected_columns))}.'
            )
        return values

    def _copy_auth_records(self, source_connection):
        content_types = {
            row['id']: (row['app_label'], row['model'])
            for row in self._read_table(source_connection, ContentType._meta.db_table)
        }

        target_content_types = {}
        for app_label, model_name in content_types.values():
            target_content_types[(app_label, model_name)], _ = (
                ContentType.objects.using('default').get_or_create(
                    app_label=app_label,
                    model=model_name,
                )
            )

        permission_map = {}
        permission_rows = self._read_table(
            source_connection, Permission._meta.db_table
        )
        for row in permission_rows:
            content_type_key = content_types.get(row['content_type_id'])
            if content_type_key is None:
                raise CommandError(
                    f"Permission {row['codename']} refers to a missing content type."
                )
            target_content_type = target_content_types[content_type_key]
            permission_map[row['id']], _ = (
                Permission.objects.using('default').get_or_create(
                    content_type=target_content_type,
                    codename=row['codename'],
                    defaults={'name': row['name']},
                )
            )

        group_map = {}
        for row in self._read_table(source_connection, Group._meta.db_table):
            group_map[row['id']], _ = Group.objects.using('default').get_or_create(
                name=row['name']
            )

        group_permission_field = Group._meta.get_field('permissions')
        group_permission_relation = self._read_many_to_many(
            source_connection, group_permission_field
        )
        for source_group_id, source_permission_ids in group_permission_relation.items():
            group = group_map.get(source_group_id)
            if group is None:
                raise CommandError(f'Group relation refers to missing group {source_group_id}.')
            missing = set(source_permission_ids) - set(permission_map)
            if missing:
                raise CommandError(
                    f'Group {source_group_id} refers to missing permission records.'
                )
            group.permissions.set(
                permission_map[permission_id]
                for permission_id in source_permission_ids
            )
            if group.permissions.count() != len(source_permission_ids):
                raise CommandError(
                    f'Permission links for group {source_group_id} did not verify.'
                )
        return group_map, permission_map

    def _read_core_many_to_many(self, source_connection, models):
        relations = {}
        for model in models:
            for field in model._meta.many_to_many:
                relations[(model, field.name)] = self._read_many_to_many(
                    source_connection, field
                )
        return relations

    def _read_many_to_many(self, source_connection, field):
        through = field.remote_field.through
        source_field = through._meta.get_field(field.m2m_field_name())
        target_field = through._meta.get_field(field.m2m_reverse_field_name())
        quoted_table = source_connection.ops.quote_name(through._meta.db_table)
        quoted_source = source_connection.ops.quote_name(source_field.column)
        quoted_target = source_connection.ops.quote_name(target_field.column)
        with source_connection.cursor() as cursor:
            cursor.execute(
                f'SELECT {quoted_source}, {quoted_target} FROM {quoted_table}'
            )
            relations = defaultdict(list)
            for source_id, target_id in cursor.fetchall():
                relations[source_id].append(target_id)
        return relations

    def _restore_core_many_to_many(self, relations, groups, permissions):
        for (model, field_name), relation_rows in relations.items():
            for source_id, target_ids in relation_rows.items():
                target_object = model._default_manager.using('default').get(
                    pk=source_id
                )
                manager = getattr(target_object, field_name)
                if model._meta.label_lower == 'core.user' and field_name == 'groups':
                    missing = set(target_ids) - set(groups)
                    if missing:
                        raise CommandError('A user refers to a missing SQLite auth group.')
                    targets = [groups[target_id] for target_id in target_ids]
                elif (
                    model._meta.label_lower == 'core.user'
                    and field_name == 'user_permissions'
                ):
                    missing = set(target_ids) - set(permissions)
                    if missing:
                        raise CommandError('A user refers to a missing SQLite permission.')
                    targets = [permissions[target_id] for target_id in target_ids]
                else:
                    field = model._meta.get_field(field_name)
                    related_model = field.remote_field.model
                    targets = related_model._default_manager.using('default').filter(
                        pk__in=target_ids
                    )
                manager.set(targets)
                if manager.count() != len(target_ids):
                    raise CommandError(
                        f'Many-to-many links for {model._meta.label}.{field_name} '
                        f'and record {source_id} did not verify.'
                    )

    def _verify_source_many_to_many(self, rows_by_model, models, relations):
        ids_by_model = {
            model: {row[model._meta.pk.attname] for row in rows_by_model[model]}
            for model in models
        }
        broken_references = []
        for (model, field_name), relation_rows in relations.items():
            field = model._meta.get_field(field_name)
            related_model = field.remote_field.model
            for source_id, target_ids in relation_rows.items():
                if source_id not in ids_by_model[model]:
                    broken_references.append(
                        f'{model._meta.label}.{field_name}: missing source {source_id}'
                    )
                if related_model in ids_by_model:
                    missing = set(target_ids) - ids_by_model[related_model]
                    if missing:
                        broken_references.append(
                            f'{model._meta.label}.{field_name}: '
                            f'{len(missing)} missing related record(s)'
                        )
        if broken_references:
            raise CommandError(
                'Many-to-many verification failed: ' + '; '.join(broken_references)
            )

    def _verify_counts(self, rows_by_model):
        mismatches = []
        for model, source_rows in rows_by_model.items():
            target_count = model._default_manager.using('default').count()
            if len(source_rows) != target_count:
                mismatches.append(
                    f'{model._meta.label}: source={len(source_rows)}, target={target_count}'
                )
        if mismatches:
            raise CommandError('Record-count verification failed: ' + '; '.join(mismatches))

    def _verify_core_foreign_keys(self, rows_by_model, models):
        ids_by_model = {
            model: {
                row[model._meta.pk.attname]
                for row in rows_by_model[model]
            }
            for model in models
        }
        broken_references = []
        for model, rows in rows_by_model.items():
            for field in model._meta.concrete_fields:
                if not field.is_relation or field.many_to_many:
                    continue
                related_model = field.remote_field.model
                if related_model not in ids_by_model:
                    continue
                missing = {
                    row[field.attname]
                    for row in rows
                    if row[field.attname] is not None
                    and row[field.attname] not in ids_by_model[related_model]
                }
                if missing:
                    broken_references.append(
                        f'{model._meta.label}.{field.name}: {len(missing)} missing target(s)'
                    )
                source_references = {
                    (row[model._meta.pk.attname], row[field.attname])
                    for row in rows
                }
                target_references = set(
                    model._default_manager.using('default').values_list(
                        model._meta.pk.attname,
                        field.attname,
                    )
                )
                if source_references != target_references:
                    broken_references.append(
                        f'{model._meta.label}.{field.name}: imported reference values differ'
                    )
        if broken_references:
            raise CommandError(
                'Foreign-key verification failed: ' + '; '.join(broken_references)
            )
