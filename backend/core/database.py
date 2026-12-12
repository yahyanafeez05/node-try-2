from django.conf import settings

if settings.DB_ENGINE == 'mongodb':
    from django_mongodb_backend import transaction
else:
    from django.db import transaction
