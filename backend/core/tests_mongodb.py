from unittest import TestCase
from unittest.mock import Mock, patch

from django.contrib.auth import get_user_model
from pymongo import ReturnDocument

from core.fields import MongoBigIntegerAutoField


class MongoBigIntegerAutoFieldTests(TestCase):
    def test_allocates_a_numeric_id_from_the_atomic_sequence(self):
        user_model = get_user_model()
        field = MongoBigIntegerAutoField()
        field.model = user_model
        connection = Mock(vendor='mongodb')
        collection = connection.get_collection.return_value
        collection.find_one_and_update.return_value = {'value': 42}

        with (
            patch('core.fields.router.db_for_write', return_value='default'),
            patch('core.fields.connections', {'default': connection}),
        ):
            value = field.get_pk_value_on_save(user_model())

        self.assertEqual(value, 42)
        connection.get_collection.assert_called_once_with('_django_id_sequences')
        collection.find_one_and_update.assert_called_once_with(
            {'_id': 'core.user'},
            {'$inc': {'value': 1}},
            upsert=True,
            return_document=ReturnDocument.AFTER,
        )

    def test_preserves_an_explicit_numeric_id_without_using_the_sequence(self):
        user_model = get_user_model()
        field = MongoBigIntegerAutoField()
        field.model = user_model
        user = user_model(id=27)

        with patch('core.fields.connections', {}):
            self.assertEqual(field.get_pk_value_on_save(user), 27)
