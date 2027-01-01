import os
import sys
from pathlib import Path
from datetime import timedelta
from urllib.parse import quote_plus

import dj_database_url
from django.core.exceptions import ImproperlyConfigured
from dotenv import load_dotenv
from corsheaders.defaults import default_headers


_LOCAL_DEVELOPMENT_CORS_ORIGIN = 'http://localhost:5173'
_TAURI_ANDROID_CORS_ORIGIN = 'https://tauri.localhost'
_PRODUCTION_CORS_DEVELOPMENT_ORIGINS = (
    _LOCAL_DEVELOPMENT_CORS_ORIGIN,
    _TAURI_ANDROID_CORS_ORIGIN,
)


def _get_bool_env(name, default=False):
    return os.getenv(name, str(default)).strip().lower() in {'1', 'true', 'yes', 'on'}


def _get_csv_env(name, default=''):
    raw_value = os.getenv(name)
    if raw_value is None:
        raw_value = default
    return [item.strip() for item in raw_value.split(',') if item.strip()]


def _ensure_https_origin(value):
    if not value:
        return value
    if '://' in value:
        return value.replace('http://', 'https://', 1)
    return f'https://{value}'


def _normalize_csrf_origins(values):
    return [_ensure_https_origin(value) for value in values]


def _is_valid_production_cors_origin(origin):
    return origin.startswith('https://') or origin in _PRODUCTION_CORS_DEVELOPMENT_ORIGINS


def _looks_like_placeholder(value):
    normalized = str(value).strip().lower()
    return any(marker in normalized for marker in ('replace-', 'your-', 'change-me', 'changeme', 'placeholder', 'example'))


# Build paths inside the project like this: BASE_DIR / 'subdir'.
BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(os.path.join(BASE_DIR, '.env'))  # Load environment variables from .env file

DEBUG = _get_bool_env('DEBUG', 'False')

SECRET_KEY = os.environ.get('SECRET_KEY')
if not SECRET_KEY:
    if DEBUG:
        SECRET_KEY = 'django-insecure-development-key-change-me'
    else:
        raise ImproperlyConfigured('SECRET_KEY must be provided through the environment when DEBUG=False.')

if not DEBUG and SECRET_KEY == 'django-insecure-development-key-change-me':
    raise ImproperlyConfigured('Production SECRET_KEY cannot use the development fallback value.')

if not DEBUG and _looks_like_placeholder(SECRET_KEY):
    raise ImproperlyConfigured('Production SECRET_KEY must be replaced with a unique random value.')

if not DEBUG and len(SECRET_KEY) < 50:
    raise ImproperlyConfigured('SECRET_KEY must be at least 50 characters for production security.')

JWT_SIGNING_KEY = os.getenv('JWT_SIGNING_KEY')
if not DEBUG:
    if not JWT_SIGNING_KEY or len(JWT_SIGNING_KEY.encode('utf-8')) < 32:
        raise ImproperlyConfigured(
            'JWT_SIGNING_KEY must be provided through the environment and be at least 32 bytes long.'
        )
    if _looks_like_placeholder(JWT_SIGNING_KEY):
        raise ImproperlyConfigured(
            'Production JWT_SIGNING_KEY must be replaced with a unique random value.'
        )
else:
    JWT_SIGNING_KEY = JWT_SIGNING_KEY or 'dummy-development-jwt-key-32-bytes-long-enough'
    
SIMPLE_JWT = {
    'ACCESS_TOKEN_LIFETIME': timedelta(minutes=int(os.getenv('JWT_ACCESS_TOKEN_LIFETIME_MINUTES', 30))),
    'REFRESH_TOKEN_LIFETIME': timedelta(days=int(os.getenv('JWT_REFRESH_TOKEN_LIFETIME_DAYS', 7))),
    'ROTATE_REFRESH_TOKENS': True,
    'BLACKLIST_AFTER_ROTATION': True,
    'UPDATE_LAST_LOGIN': False,
    
    'ALGORITHM': 'HS256',
    'SIGNING_KEY': JWT_SIGNING_KEY,
    'VERIFYING_KEY': None,
    'AUDIENCE': None,
    'ISSUER': None,
    'JWK_URL': None,
    'LEEWAY': 0,
    
    'AUTH_HEADER_TYPES': ('Bearer',),
    'AUTH_HEADER_NAME': 'HTTP_AUTHORIZATION',
    'USER_ID_FIELD': 'id',
    'USER_ID_CLAIM': 'user_id',
    'USER_AUTHENTICATION_RULE': 'rest_framework_simplejwt.authentication.default_user_authentication_rule',
    
    'AUTH_TOKEN_CLASSES': ('rest_framework_simplejwt.tokens.AccessToken',),
    'TOKEN_TYPE_CLAIM': 'token_type',
    'TOKEN_USER_CLASS': 'rest_framework_simplejwt.models.TokenUser',
    
    'JTI_CLAIM': 'jti',
    
    'SLIDING_TOKEN_REFRESH_EXP_CLAIM': 'refresh_exp',
    'SLIDING_TOKEN_LIFETIME': timedelta(minutes=5),
    'SLIDING_TOKEN_REFRESH_LIFETIME': timedelta(days=1),
}

# Quick-start development settings - unsuitable for production
# See https://docs.djangoproject.com/en/6.1/howto/deployment/checklist/

# SECURITY WARNING: keep the secret key used in production secret!
# SECURITY WARNING: don't run with debug turned on in production!
ALLOWED_HOSTS = _get_csv_env('ALLOWED_HOSTS', 'localhost,127.0.0.1,0.0.0.0,10.112.184.228,10.235.181.228')


# Application definition

INSTALLED_APPS = [
 
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',
    'sales',
    'auth.apps.AuthConfig',
    'inventory',
    'reports',
    'procurement',
    'expenses',
    'feedback',
    'rest_framework',
    'pharmacy',
    'medicine',
    'corsheaders',
    'rest_framework_simplejwt.token_blacklist',
    'django.contrib.gis',
]

# Use the custom user model defined in the auth app (app label 'auth_app')
AUTH_USER_MODEL = 'auth_app.User'

MIDDLEWARE = [
    'corsheaders.middleware.CorsMiddleware',
    'django.middleware.security.SecurityMiddleware',
    'whitenoise.middleware.WhiteNoiseMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
    'social_django.middleware.SocialAuthExceptionMiddleware',
]

ROOT_URLCONF = 'main.urls'

TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'DIRS': [],
        'APP_DIRS': True,
        'OPTIONS': {
            'context_processors': [
                'django.template.context_processors.request',
                'django.contrib.auth.context_processors.auth',
                'django.contrib.messages.context_processors.messages',
            ],
        },
    },
]

WSGI_APPLICATION = 'main.wsgi.application'


# Database
# https://docs.djangoproject.com/en/6.1/ref/settings/#databases

def _build_database_config():
    """Return a valid PostGIS PostgreSQL database config.

    DATABASE_URL is authoritative when configured. DB_* variables are only a
    fallback for local development and Docker Compose.
    """
    env_database_url = os.getenv('DATABASE_URL', '').strip()
    if env_database_url:
        config = dj_database_url.config(
            default=env_database_url,
            conn_max_age=600,
            conn_health_checks=True,
        )
        config['ENGINE'] = 'django.contrib.gis.db.backends.postgis'
        return config

    db_name = os.getenv('DB_NAME')
    db_user = os.getenv('DB_USER')
    db_password = os.getenv('DB_PASSWORD')
    db_host = os.getenv('DB_HOST', '127.0.0.1')
    db_port = os.getenv('DB_PORT', '5432')
    db_sslmode = os.getenv('DB_SSLMODE', 'disable')

    if not all([db_name, db_user, db_password]):
        raise ImproperlyConfigured(
            'Database configuration is missing. Set DATABASE_URL or provide DB_NAME, '
            'DB_USER, DB_PASSWORD. For local PostgreSQL/PostGIS use a URL like: '
            'postgresql://<user>:<password>@127.0.0.1:5432/<database>?sslmode=disable'
        )

    database_url = (
        f'postgresql://{quote_plus(db_user)}:{quote_plus(db_password)}'
        f'@{db_host}:{db_port}/{db_name}?sslmode={db_sslmode}'
    )
    config = dj_database_url.parse(
        database_url,
        conn_max_age=600,
        conn_health_checks=True,
    )
    config['ENGINE'] = 'django.contrib.gis.db.backends.postgis'
    return config


_configured_database_url = os.getenv('DATABASE_URL', '').strip()
if DEBUG and _configured_database_url:
    raise ImproperlyConfigured('DEBUG must be False when DATABASE_URL is configured.')
if not DEBUG and not _configured_database_url:
    raise ImproperlyConfigured('DATABASE_URL must be configured for production deployment.')
DATABASES = {'default': _build_database_config()}


# Password validation
# https://docs.djangoproject.com/en/6.1/ref/settings/#auth-password-validators

AUTH_PASSWORD_VALIDATORS = [
    {
        'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator',
    },
]


# Internationalization
# https://docs.djangoproject.com/en/6.1/topics/i18n/

LANGUAGE_CODE = 'en-us'

TIME_ZONE = 'UTC'

USE_I18N = True

USE_TZ = True


# Static files (CSS, JavaScript, Images)
# https://docs.djangoproject.com/en/6.1/howto/static-files/

STATIC_URL = os.getenv('STATIC_URL', '/static/')
STATIC_ROOT = BASE_DIR / 'staticfiles'
STATICFILES_DIRS = [BASE_DIR / 'static']
STATICFILES_STORAGE = 'whitenoise.storage.CompressedManifestStaticFilesStorage'
MEDIA_URL = os.getenv('MEDIA_URL', '/media/')
_media_root_setting = os.getenv('MEDIA_ROOT', 'media').strip()
_configured_media_root = Path(_media_root_setting).expanduser()
if DEBUG:
    MEDIA_ROOT = (_configured_media_root if _configured_media_root.is_absolute()
                  else BASE_DIR / _configured_media_root).resolve()
    MEDIA_ROOT.mkdir(parents=True, exist_ok=True)
else:
    if not _media_root_setting:
        raise ImproperlyConfigured(
            'Set MEDIA_ROOT to an absolute path on a mounted durable filesystem when DEBUG=False.'
        )
    if not _configured_media_root.is_absolute():
        raise ImproperlyConfigured(
            'Production MEDIA_ROOT must be an absolute path on a mounted durable filesystem.'
        )
    MEDIA_ROOT = _configured_media_root.resolve()
    if MEDIA_ROOT == BASE_DIR or BASE_DIR in MEDIA_ROOT.parents:
        raise ImproperlyConfigured(
            'Production MEDIA_ROOT must be outside the application directory and point to a mounted durable filesystem.'
        )
    if not MEDIA_ROOT.is_dir():
        raise ImproperlyConfigured(
            f'Production MEDIA_ROOT {MEDIA_ROOT} does not exist; mount the durable media volume before startup.'
        )

LOGGING = {
    'version': 1,
    'disable_existing_loggers': False,
    'formatters': {
        'console': {
            'format': '[%(asctime)s] %(levelname)s %(name)s %(message)s',
        },
    },
    'handlers': {
        'console': {
            'class': 'logging.StreamHandler',
            'stream': sys.stdout,
            'formatter': 'console',
        },
    },
    'root': {
        'handlers': ['console'],
        'level': 'INFO' if DEBUG else 'WARNING',
    },
}


# Email
# Token Expiry Settings
EMAIL_VERIFICATION_TOKEN_EXPIRY_HOURS = int(os.getenv('EMAIL_VERIFICATION_TOKEN_EXPIRY_HOURS', 24))
PASSWORD_RESET_TOKEN_EXPIRY_HOURS = int(os.getenv('PASSWORD_RESET_TOKEN_EXPIRY_HOURS', 24))

EMAIL_BACKEND = os.getenv(
    'EMAIL_BACKEND',
    'django.core.mail.backends.smtp.EmailBackend',
).strip()
EMAIL_HOST = os.getenv('EMAIL_HOST', 'smtp.gmail.com').strip()
EMAIL_PORT = int(os.getenv('EMAIL_PORT', '587'))
EMAIL_USE_TLS = _get_bool_env('EMAIL_USE_TLS', 'True')
EMAIL_USE_SSL = _get_bool_env('EMAIL_USE_SSL', 'False')
EMAIL_HOST_USER = os.getenv('EMAIL_HOST_USER', '').strip()
EMAIL_HOST_PASSWORD = os.getenv('EMAIL_HOST_PASSWORD', '').strip()
EMAIL_TIMEOUT = int(os.getenv('EMAIL_TIMEOUT', '15'))
DEFAULT_FROM_EMAIL = os.getenv('DEFAULT_FROM_EMAIL', '').strip()
FEEDBACK_RECIPIENT_EMAIL = os.getenv(
    'FEEDBACK_RECIPIENT_EMAIL',
    'codemaniac13@gmail.com' if DEBUG else '',
).strip()
FRONTEND_URL = os.getenv(
    'FRONTEND_URL',
    'http://localhost:5173' if DEBUG else '',
).strip().rstrip('/')
if EMAIL_TIMEOUT <= 0:
    raise ImproperlyConfigured('EMAIL_TIMEOUT must be a positive number of seconds.')
if EMAIL_USE_TLS and EMAIL_USE_SSL:
    raise ImproperlyConfigured('EMAIL_USE_TLS and EMAIL_USE_SSL cannot both be enabled.')
if not DEBUG:
    required_email_settings = {
        'EMAIL_HOST_USER': EMAIL_HOST_USER,
        'EMAIL_HOST_PASSWORD': EMAIL_HOST_PASSWORD,
        'DEFAULT_FROM_EMAIL': DEFAULT_FROM_EMAIL,
        'FEEDBACK_RECIPIENT_EMAIL': FEEDBACK_RECIPIENT_EMAIL,
    }
    missing_email_settings = [
        name for name, value in required_email_settings.items()
        if not str(value).strip() or _looks_like_placeholder(value)
    ]
    if missing_email_settings:
        raise ImproperlyConfigured(
            'Production email configuration must provide: ' + ', '.join(missing_email_settings) + '.'
        )
    if EMAIL_BACKEND != 'django.core.mail.backends.smtp.EmailBackend':
        raise ImproperlyConfigured('Production email must use Django SMTP EmailBackend.')
    if EMAIL_HOST != 'smtp.gmail.com' or EMAIL_PORT != 587 or not EMAIL_USE_TLS or EMAIL_USE_SSL:
        raise ImproperlyConfigured(
            'Production Gmail SMTP must use smtp.gmail.com:587 with TLS enabled and SSL disabled.'
        )

# OAuth Configuration

SOCIAL_AUTH_GOOGLE_OAUTH2_KEY = os.getenv('GOOGLE_CLIENT_ID', '')

# Rate Limiting
REST_FRAMEWORK = {
    'DEFAULT_AUTHENTICATION_CLASSES': (
        'rest_framework_simplejwt.authentication.JWTAuthentication',
    ),
    'DEFAULT_PERMISSION_CLASSES': (
        'rest_framework.permissions.IsAuthenticated',
    ),
    'DEFAULT_THROTTLE_CLASSES': [
        'rest_framework.throttling.AnonRateThrottle',
        'rest_framework.throttling.UserRateThrottle',
    ],
    'DEFAULT_THROTTLE_RATES': {
        'anon': '10/minute',
        'user': '60/minute',
        'register': '5/hour',
        'login': '10/minute',
        'password_reset': '3/hour',
        'email_verification': '5/hour',
    },
    'DEFAULT_RENDERER_CLASSES': [
        'rest_framework.renderers.JSONRenderer',
    ],
}

# Development may opt into open CORS; production defaults to an explicit allowlist.
CORS_ALLOW_ALL_ORIGINS = _get_bool_env('CORS_ALLOW_ALL_ORIGINS', str(DEBUG))
CORS_ALLOW_CREDENTIALS = False
CORS_ALLOW_HEADERS = (*default_headers, 'idempotency-key')

# Or more securely (recommended)
_default_cors_origins = (
    'http://localhost:3000,http://localhost:5173,http://localhost:5174,http://localhost:8000,'
    'http://127.0.0.1:3000,http://127.0.0.1:5173,http://127.0.0.1:8000,http://10.235.181.228:8000'
    if DEBUG and FRONTEND_URL else FRONTEND_URL
)
CORS_ALLOWED_ORIGINS = _get_csv_env(
    'CORS_ALLOWED_ORIGINS',
    _default_cors_origins,
)
if not DEBUG:
    for origin in _PRODUCTION_CORS_DEVELOPMENT_ORIGINS:
        if origin not in CORS_ALLOWED_ORIGINS:
            CORS_ALLOWED_ORIGINS.append(origin)
_default_csrf_trusted_origins = (
    'http://localhost:3000,http://localhost:5173,http://localhost:5174,http://localhost:8000,'
    'http://127.0.0.1:3000,http://127.0.0.1:5173,http://127.0.0.1:8000,http://10.235.181.228:8000'
    if DEBUG else ''
)
CSRF_TRUSTED_ORIGINS = _normalize_csrf_origins(
    _get_csv_env(
        'CSRF_TRUSTED_ORIGINS',
        _default_csrf_trusted_origins,
    )
)
if not DEBUG:
    required_origins = ('ALLOWED_HOSTS',)
    missing_origins = [name for name in required_origins if not os.getenv(name, '').strip()]
    if missing_origins:
        raise ImproperlyConfigured(
            'Production must explicitly configure ' + ', '.join(missing_origins) + '.'
        )
    if any(
        _looks_like_placeholder(value)
        for values in (ALLOWED_HOSTS, CORS_ALLOWED_ORIGINS, CSRF_TRUSTED_ORIGINS)
        for value in values
    ):
        raise ImproperlyConfigured('Production host and origin values must replace all placeholders.')
    if any(not _is_valid_production_cors_origin(origin) for origin in CORS_ALLOWED_ORIGINS):
        raise ImproperlyConfigured('Production CORS_ALLOWED_ORIGINS must contain HTTPS origins only.')
    if _get_bool_env('CORS_ALLOW_ALL_ORIGINS', 'False'):
        raise ImproperlyConfigured('CORS_ALLOW_ALL_ORIGINS must be False when DEBUG=False.')
    if '*' in ALLOWED_HOSTS:
        raise ImproperlyConfigured('ALLOWED_HOSTS cannot contain * when DEBUG=False.')
    if '*' in CORS_ALLOWED_ORIGINS or '*' in CSRF_TRUSTED_ORIGINS:
        raise ImproperlyConfigured('Production CORS and CSRF origins must be explicitly allowlisted.')

SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')
SECURE_SSL_REDIRECT = not DEBUG
SESSION_COOKIE_SECURE = not DEBUG
CSRF_COOKIE_SECURE = not DEBUG
SECURE_HSTS_SECONDS = int(os.getenv('SECURE_HSTS_SECONDS', '0'))
SECURE_HSTS_INCLUDE_SUBDOMAINS = _get_bool_env('SECURE_HSTS_INCLUDE_SUBDOMAINS', 'False')
SECURE_HSTS_PRELOAD = _get_bool_env('SECURE_HSTS_PRELOAD', 'False')
SECURE_CONTENT_TYPE_NOSNIFF = _get_bool_env('SECURE_CONTENT_TYPE_NOSNIFF', 'True')
X_FRAME_OPTIONS = 'DENY'

# Jazzmin configuration
JAZZMIN_SETTINGS = {
    'site_title': 'Cafsule Admin',
    'site_header': 'Cafsule',
    'site_brand': 'Cafsule Pharmacy',
    'welcome_sign': 'Welcome to Cafsule Admin',
    'show_sidebar': True,
    'navigation_expanded': True,
    'hide_apps': [],
    'hide_models': [],
    'order_with_respect_to': [
        'auth_app',
        'sales',
        'inventory',
        'procurement',
        'expenses',
        'pharmacy',
        'medicine',
        'reports',
    ],
    'icons': {
        'auth_app.user': 'fas fa-user',
        'sales.sale': 'fas fa-cash-register',
        'inventory.inventorybatch': 'fas fa-boxes',
        'procurement.purchase': 'fas fa-file-invoice-dollar',
        'pharmacy.pharmacybrand': 'fas fa-clinic-medical',
        'medicine.medicine': 'fas fa-pills',
    },
    'custom_css': 'custom_glass.css',
    'custom_js': None,
    'show_ui_builder': False,
    'language_chooser': False,
}

JAZZMIN_UI_TWEAKS = {
    'theme': 'flatly',
    'accent': 'accent-primary',
    'navbar': 'navbar-white navbar-light',
    'sidebar': 'sidebar-dark-primary',
    'sidebar_nav_flat_style': True,
    'sidebar_nav_legacy_style': False,
    'sidebar_nav_compact_style': False,
    'brand_colour': 'navbar-light',
    'button_classes': {
        'primary': 'btn-primary',
        'secondary': 'btn-secondary',
        'info': 'btn-info',
        'warning': 'btn-warning',
        'danger': 'btn-danger',
        'success': 'btn-success',
    },
}

# Celery Configuration
CELERY_BROKER_URL = os.getenv('CELERY_BROKER_URL', 'memory://')
CELERY_RESULT_BACKEND = os.getenv('CELERY_RESULT_BACKEND', 'db+sqlite:///celery-results.db')
CELERY_ACCEPT_CONTENT = ['json']
CELERY_TASK_SERIALIZER = 'json'
CELERY_RESULT_SERIALIZER = 'json'
CELERY_TIMEZONE = 'UTC'
CELERY_TASK_TRACK_STARTED = True
CELERY_TASK_TIME_LIMIT = 30 * 60  # 30 minutes
CELERY_TASK_ALWAYS_EAGER = os.getenv('CELERY_TASK_ALWAYS_EAGER', 'True').lower() == 'true'  # Synchronous execution by default
SESSION_ENGINE = 'django.contrib.sessions.backends.signed_cookies'
