release: python manage.py test pages
web: env MALLOC_ARENA_MAX=2 gunicorn config.wsgi --workers 1 --threads 16 --keep-alive 95
