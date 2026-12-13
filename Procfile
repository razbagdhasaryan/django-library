release: python manage.py migrate --noinput
web: gunicorn library.wsgi:application --workers 3
