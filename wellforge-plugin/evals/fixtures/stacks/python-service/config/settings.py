SECRET_KEY = "fixture-only"
DEBUG = True
ALLOWED_HOSTS = ["*"]
INSTALLED_APPS = ["ninja", "catalog"]
ROOT_URLCONF = "config.urls"
DATABASES: dict[str, dict[str, object]] = {}
