from django.conf import settings
from django.db import connections, models, router
from pymongo import ReturnDocument


class MongoBigIntegerAutoField(models.BigIntegerField):
    def __init__(self, *args, **kwargs):
        kwargs.update(
            auto_created=True,
            db_column='_id',
            editable=False,
            primary_key=True,
            serialize=False,
        )
        super().__init__(*args, **kwargs)

    def get_internal_type(self):
        return 'BigIntegerField'

    def get_pk_value_on_save(self, instance):
        if instance.pk is not None:
            return instance.pk

        using = instance._state.db or router.db_for_write(
            instance.__class__, instance=instance
        )
        connection = connections[using]
        if connection.vendor != 'mongodb':
            raise RuntimeError(
                'MongoBigIntegerAutoField requires the MongoDB database backend.'
            )

        sequence = connection.get_collection('_django_id_sequences')
        document = sequence.find_one_and_update(
            {'_id': self.model._meta.label_lower},
            {'$inc': {'value': 1}},
            upsert=True,
            return_document=ReturnDocument.AFTER,
        )
        return document['value']


def primary_key_field():
    if settings.DB_ENGINE == 'mongodb':
        return MongoBigIntegerAutoField()
    return models.BigAutoField(
        auto_created=True,
        primary_key=True,
        serialize=False,
        verbose_name='ID',
    )
