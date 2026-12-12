from django.conf import settings
from django.db import OperationalError, connections, models, router
from pymongo import ReturnDocument
from pymongo.errors import PyMongoError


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

        try:
            sequence = connection.get_collection('_django_id_sequences')
            document = sequence.find_one_and_update(
                {'_id': self.model._meta.label_lower},
                {'$inc': {'value': 1}},
                upsert=True,
                return_document=ReturnDocument.AFTER,
            )
        except PyMongoError as error:
            raise OperationalError(
                'Unable to allocate a MongoDB primary key.'
            ) from error

        if document is None or 'value' not in document:
            raise OperationalError(
                'MongoDB did not return a value for the primary-key sequence.'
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
