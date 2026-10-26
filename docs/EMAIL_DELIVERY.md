# Email delivery

The project uses Django's standard SMTP email backend. Registration, OTP,
verification, password reset, approval, and feedback messages all use Django's
configured mail connection. Production settings require Gmail SMTP on
`smtp.gmail.com:587` with STARTTLS enabled and implicit SSL disabled.

## Gmail account setup

Use a Google App Password for `EMAIL_HOST_PASSWORD`; do not use the normal
Google account password. App Passwords require 2-Step Verification on the
Google account and may be unavailable for some managed or Advanced Protection
accounts. Create the App Password in the Google Account security settings and
enter it without the spaces displayed by Google. Configure `EMAIL_HOST_USER`
with that Gmail account. `DEFAULT_FROM_EMAIL` should be the same address, or a
send-as address that Gmail permits for that account.

Keep the account name and App Password in local `.env` or the hosting
provider's secret environment settings. Never commit or share them. Configure
`FEEDBACK_RECIPIENT_EMAIL` as the mailbox that should receive feedback
notifications.

## Render configuration

Set the required SMTP values in the Render web service environment. Use the
backend's Django email settings in `.env.example`; the sender, Gmail account,
App Password, and feedback recipient must come from the operator's account.
The app does not require Resend.

The email diagnostic performs DNS and TCP checks and opens an authenticated
SMTP/TLS connection, but sends no email unless `--recipient` is supplied:

```sh
python manage.py email_diagnostic
```

It sends one test message only when an explicitly controlled recipient is
provided:

```sh
python manage.py email_diagnostic --recipient you-control@example.com
```

The no-recipient check contacts Gmail to authenticate, so run it only when
you want to test connectivity from that environment. A successful submission
means Gmail accepted the message; it does not guarantee inbox placement. No
real SMTP connection or email send was performed during repository validation.

## Celery and Redis

Redis is not required for Django startup. Registration sends its OTP task
inline. OTP resend/request paths use Celery and fall back to inline task
execution if publishing fails. Without a configured broker and worker, those
requests can send email in the web process and may take longer to complete.

For asynchronous delivery, configure `CELERY_BROKER_URL` and
`CELERY_RESULT_BACKEND` from a separately provisioned Redis service and run a
Celery worker using `celery -A main worker --loglevel=info`. Do not set these
to `localhost` in Render; a separate worker service and reachable Redis
instance are required. No Redis service is required for basic application
startup.
