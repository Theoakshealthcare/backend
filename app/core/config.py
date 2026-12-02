import json
import logging
import os
from typing import Annotated, Any, Dict, List, Literal, Optional, Union
from urllib.parse import urlsplit

from pydantic import AnyHttpUrl, EmailStr, model_validator, validator
from pydantic_settings import BaseSettings, NoDecode


# Last resort for PAYMENT_CALLBACK_URL when neither it nor KYC_WIDGET_PUBLIC_BASE_URL is set (local development).
PAYMENT_CALLBACK_FALLBACK = "https://www.oaklycare.com/payment/callback"

# Deep-link schemes the hosted KYC widget page may send the caregiver back to (KD2). The app's own scheme only in production; Expo's
# development schemes elsewhere. Never a web scheme.
KYC_RETURN_SCHEMES = ("oaklycarecaregivermobile", "oaklycaregiver")
KYC_RETURN_DEV_SCHEMES = ("exp", "exps")


class Settings(BaseSettings):
    ENVIRONMENT: str = "development"
    API_V1_STR: str = "/api/v1"
    # Required, no defaults: the app refuses to start without them.
    SECRET_KEY: str
    DATABASE_URL: str
    # Comma-separated Fernet keys. The first encrypts; all of them can decrypt
    # (lets the key be rotated without downtime, see scripts/reencrypt_health_data.py).
    VITALS_ENCRYPTION_KEY: str
    # 60 minutes for access token
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 60
    # 7 days for refresh token
    REFRESH_TOKEN_EXPIRE_DAYS: int = 7
    # BACKEND_CORS_ORIGINS is a JSON-formatted list of origins
    # e.g: '["http://localhost", "http://localhost:4200", "http://localhost:3000"]'
    # NoDecode: pydantic-settings would JSON-decode a List env value before our validator runs and
    # fail on '' or a comma-separated list; the validators below accept all three forms.
    BACKEND_CORS_ORIGINS: Annotated[List[AnyHttpUrl], NoDecode] = []

    @validator("BACKEND_CORS_ORIGINS", pre=True)
    def assemble_cors_origins(cls, v: Union[str, List[str]]) -> Union[List[str], str]:
        if isinstance(v, str):
            if v.strip().startswith("["):
                try:
                    return json.loads(v)
                except json.JSONDecodeError:
                    pass
            return [i.strip() for i in v.split(",") if i.strip()]
        elif isinstance(v, list):
            return v
        raise ValueError(v)

    PROJECT_NAME: str = "Oaklycare"
    
    # Email
    RESEND_KEY: str = ""
    EMAILS_FROM_EMAIL: Optional[EmailStr] = None
    EMAILS_FROM_NAME: Optional[str] = None

    @validator("EMAILS_FROM_NAME")
    def get_project_name(cls, v: Optional[str], values: Dict[str, Any]) -> str:
        if not v:
            return values["PROJECT_NAME"]
        return v

    EMAIL_RESET_TOKEN_EXPIRE_HOURS: int = 48
    EMAIL_TEMPLATES_DIR: str = "app/templates/emails"
    
    # OTP
    OTP_EXPIRE_MINUTES: int = 10

    # Caregiver KYC (Dojah, as of 2026-10-30), docs/plans/2026-10-27-caregiver-kyc-design.md section 9.3 and the Dojah delta
    # (docs/plans/2026-10-30-caregiver-kyc-dojah-delta.md). The app id and public key are public (the API hands them to the app with
    # the widget id so they can rotate without a release); the secret key, the webhook secret and the fingerprint key live only in
    # server env. DOJAH_WEBHOOK_SECRET is the "Secret" of the webhook in the Dojah dashboard, NOT the API secret key.
    DOJAH_BASE_URL: str = "https://api.dojah.io"  # live; sandbox (test_ keys) is https://sandbox.dojah.io (the live host answers 401 to test keys)
    DOJAH_APP_ID: str = ""
    DOJAH_PUBLIC_KEY: str = ""
    DOJAH_SECRET_KEY: str = ""
    DOJAH_WIDGET_ID: str = ""
    DOJAH_WEBHOOK_SECRET: str = ""
    DOJAH_FACE_MATCH_THRESHOLD: int = 70  # Dojah's selfie confidence_value (0-100) a face step must reach; as Timp and Weysure
    KYC_FINGERPRINT_KEY: str = ""
    # KD2, the hosted widget page. The absolute origin a phone can reach this API at (https in production, where it is required);
    # POST .../identity-verification/sessions returns "<this>/api/v1/kyc/widget/<signed token>" as widget_url. KYC_RETURN_URL is the
    # deep link the page sends the caregiver back to; it is only ever read from here, never from a request, and its scheme must be in
    # an allow-list (see _check_kyc_widget_urls).
    KYC_WIDGET_PUBLIC_BASE_URL: str = ""
    KYC_RETURN_URL: str = "oaklycarecaregivermobile://kyc/return"
    KYC_MAX_ATTEMPTS: int = 3
    KYC_SESSION_TTL_HOURS: int = 24
    KYC_FACE_THRESHOLD: int = 85  # a placeholder until the K0 spike tunes it
    KYC_FACE_FLOOR: int = 70
    KYC_ALERT_EMAIL: str = ""  # who is told when the Dojah wallet is empty or the key is refused (owner question O5); empty = log only
    KYC_POLICY_VERSION: str = "kyc-2026-10"  # the consent text version recorded with identity_verification consents
    
    # Paystack Configuration
    PAYSTACK_SECRET_KEY: str = ""
    PAYSTACK_PUBLIC_KEY: str = ""
    PAYSTACK_BASE_URL: str = "https://api.paystack.co"  # the local end-to-end script points this at a fake
    # Where Paystack sends the in-app browser after paying: the API's own GET /payment/callback page (a static "confirming your
    # payment, return to the app" page). Leave empty to derive it from KYC_WIDGET_PUBLIC_BASE_URL (the API's public origin);
    # with neither set it falls back to PAYMENT_CALLBACK_FALLBACK (the website, which has no such page: local development only).
    PAYMENT_CALLBACK_URL: str = ""
    # v1: the patient app hides the Oakly wallet, so credit put there would be stranded. Off, a Super Admin cannot choose
    # the wallet destination for a refund (approve with destination "wallet", or switch a failed refund to the wallet):
    # 409 wallet_refunds_disabled. Refunds go to the original payment method. Turn on once the wallet is visible to users.
    REFUND_WALLET_CREDIT_ENABLED: bool = False
    
    # Background jobs (ARQ worker) and dispatch tunables.
    REDIS_URL: str = "redis://localhost:6379/0"
    PAYMENT_LINK_TTL_MINUTES: int = 30  # an unpaid booking is cancelled after this long
    ARRIVAL_EARLIEST_MINUTES_BEFORE: int = 60  # the caregiver's "I've arrived" is allowed from this long before the visit starts
    LOCATION_FRESHNESS_MINUTES: int = 15  # a caregiver fix older than this counts as "stale" and ranks below a fresh one at the same distance
    # An available, approved caregiver is matched on their last known fix for this long (the app only reports while it is open,
    # so a pocketed phone must not silently stop the offers). Beyond it they are not matched and get a "location_stale" nudge.
    AVAILABLE_LOCATION_MAX_HOURS: int = 6
    LOCATION_NUDGE_MIN_GAP_HOURS: int = 24  # at most one "update your location" push per caregiver in this window
    LOCATION_NUDGE_QUIET_START_HOUR: int = 21  # no nudge from this hour (HOME_TIMEZONE, 0-23) ...
    LOCATION_NUDGE_QUIET_END_HOUR: int = 7  # ... until this hour
    # Care alerts (slice 1c, app/services/care_alerts.py). One alert per patient + type + severity inside the window; a repeat only
    # bumps the count. A reading recorded longer ago than the max age (a back-filled entry) raises no alert.
    CARE_ALERT_VITAL_DEBOUNCE_MINUTES: int = 240
    CARE_ALERT_CRITICAL_DEBOUNCE_MINUTES: int = 30
    CARE_ALERT_TASK_DEBOUNCE_MINUTES: int = 720
    CARE_ALERT_VITAL_MAX_AGE_MINUTES: int = 360
    CARE_ALERT_SWEEP_LOOKBACK_HOURS: int = 6  # the missed-task sweep looks at visits that ended this recently
    CARE_ALERT_MIN_SLOT_OVERLAP_MINUTES: int = 30  # a visit must overlap a task's time slot by this much for the task to be due in it
    LIVE_IN_MINUTES: int = 1440  # the length of the "Live-in" booking choice (0 turns it off); priced like any other length, accepted above a service's catalogue maximum
    CHAT_OPEN_HOURS_AFTER_VISIT: int = 24  # a booking chat can still be written in this long after the visit was completed
    # A payment that lands after the unpaid-expiry cancel reinstates the booking only if the visit is
    # at least this far ahead; otherwise it is flagged for a refund.
    LATE_PAYMENT_REINSTATE_MIN_LEAD_MINUTES: int = 60
    MATCH_RADIUS_KM: float = 20
    DISPATCH_WAVE_SIZE: int = 8  # caregivers notified per wave
    DISPATCH_WAVE_MINUTES: int = 10  # how long a wave waits for an accept before the next one
    UNMATCHED_SLA_MINUTES: int = 30  # a paid booking nobody accepted within this long is in the admin unmatched queue
    NO_SHOW_GRACE_MINUTES: int = 15  # an accepted booking not started this long after its start time is flagged
    DISPATCH_ESCALATE_MINUTES: int = 30  # total dispatch time before the booking is unmatched

    # Caregiver app: push notifications (Expo), visit code and home summary.
    EXPO_PUSH_URL: str = "https://exp.host/--/api/v2/push/send"
    EXPO_PUSH_TIMEOUT_SECONDS: float = 5  # the push runs inline after payment settles, so keep it short
    EXPO_ACCESS_TOKEN: Optional[str] = None  # only if "enhanced push security" is on for the Expo project
    VISIT_CODE_MAX_ATTEMPTS: int = 3  # wrong codes before the visit code locks
    VISIT_CODE_LOCK_MINUTES: int = 15
    VISIT_DAY_MISSED_GRACE_MINUTES: int = 60  # a recurring booking's day not started this long after it ended is marked missed
    HOME_TIMEZONE: str = "Africa/Lagos"  # what "today" means on the caregiver home screen

    # Admin console auth (AD-FR-81). Admin tokens are separate from app-user tokens (aud="admin").
    ADMIN_ACCESS_TOKEN_MINUTES: int = 15
    ADMIN_MFA_TOKEN_MINUTES: int = 5  # how long the password step stays valid while the code is entered
    ADMIN_IDLE_TIMEOUT_MINUTES: int = 30  # a refresh token not used within this window dies
    ADMIN_SESSION_MAX_HOURS: int = 12  # absolute cap on one login session, however active
    ADMIN_INVITE_HOURS: int = 48
    # Admin e-mails about caregiver onboarding (app/services/admin_notify.py). They go to every active admin who may approve
    # caregivers; ADMIN_NOTIFY_EMAIL is one extra address (empty = none). ADMIN_CONSOLE_URL is the console origin the links use.
    ADMIN_NOTIFY_EMAIL: str = ""
    ADMIN_CONSOLE_URL: str = "https://admin.oaklycare.com"
    ADMIN_MAX_FAILED_LOGINS: int = 10  # wrong TOTP codes (password already proven) before the account locks
    # Lock length per consecutive lock; the last entry repeats. Resets on a successful MFA.
    ADMIN_LOCKOUT_TIERS_MINUTES: Annotated[List[int], NoDecode] = [15, 60, 1440]

    @validator("ADMIN_LOCKOUT_TIERS_MINUTES", pre=True)
    def assemble_lockout_tiers(cls, v: Any) -> Any:
        if isinstance(v, str):
            if v.strip().startswith("["):
                return json.loads(v)
            tiers = [i.strip() for i in v.split(",") if i.strip()]
            return tiers or [15, 60, 1440]  # empty = keep the default
        return v

    # Password stage: per (email, client IP), never a hard lock. After this many failures every
    # attempt is answered 429 for a wait that doubles with each further failure, up to the cap.
    ADMIN_PASSWORD_FREE_ATTEMPTS: int = 5
    ADMIN_PASSWORD_BACKOFF_SECONDS: int = 30
    ADMIN_PASSWORD_BACKOFF_MAX_SECONDS: int = 900
    ADMIN_AUTH_IP_LIMIT: int = 30  # login/MFA/invite calls per client IP per window
    ADMIN_AUTH_IP_WINDOW_SECONDS: int = 60
    # App users changing their password (POST /auth/change-password): per user, never a hard lock. Same shape as the
    # admin password stage: after this many wrong current passwords every call is answered 429 for a doubling wait.
    CHANGE_PASSWORD_FREE_ATTEMPTS: int = 5
    CHANGE_PASSWORD_BACKOFF_SECONDS: int = 30
    CHANGE_PASSWORD_BACKOFF_MAX_SECONDS: int = 900
    # Password reset by emailed 5-digit code (POST /auth/password-recovery, /auth/reset-password).
    PASSWORD_RESET_CODE_EXPIRE_MINUTES: int = 15
    PASSWORD_RESET_CODE_MAX_ATTEMPTS: int = 5  # wrong codes per email; then the code is dead until a new one is requested
    # Across ALL codes of one address: wrong tries per 24 h (window opens at the first), so asking for fresh codes cannot
    # reset the guess budget; past it every reset attempt is 429 ``too_many_attempts`` with Retry-After, and no code is sent.
    PASSWORD_RESET_CODE_MAX_ATTEMPTS_PER_DAY: int = 20
    PASSWORD_RESET_REQUESTS_PER_HOUR: int = 3  # emails sent per address per hour; further requests get the same 200 and no mail
    # While the shipped caregiver app still pastes the long token, the email also carries it and
    # ``POST /auth/reset-password {token, new_password}`` still works. Set False once that app version is retired.
    PASSWORD_RESET_LEGACY_TOKEN_ENABLED: bool = True
    # Reverse proxies whose X-Forwarded-For is believed (CIDRs or addresses, comma-separated or
    # JSON list). Empty = trust nobody: the client IP is the direct peer.
    TRUSTED_PROXIES: Annotated[List[str], NoDecode] = []

    @validator("TRUSTED_PROXIES", pre=True)
    def assemble_trusted_proxies(cls, v: Union[str, List[str]]) -> Union[List[str], str]:
        if isinstance(v, str):
            if v.strip().startswith("["):
                return json.loads(v)
            return [i.strip() for i in v.split(",") if i.strip()]
        return v
    ADMIN_TOTP_ISSUER: str = "Oakly Admin"
    # Care packages (docs/plans/2026-11-30-care-packages.md). The VIP number is the owner's WhatsApp line for the custom
    # subscription; it may change, so it is config. Digits only after the plus sign.
    CARE_PACKAGE_VIP_WHATSAPP: str = "+353830266153"
    CARE_PACKAGE_MAX_TERM_MONTHS: int = 12  # a package is paid upfront for 1..this many months
    CARE_PACKAGE_PAYMENT_WINDOW_HOURS: int = 24  # an unpaid package order expires this long after it was made
    # Selection rule for a patient who picked BOTH carer and nurse tasks but no special condition: the PDF offers the
    # Combo only with a condition, so the default is the nurse family (a nurse can do personal care too).
    CARE_PACKAGE_MIXED_NO_CONDITION_FAMILY: Literal["nurse", "combo"] = "nurse"
    # The default monthly schedule of ONE carer or nurse slot (the owner's, 2026-11-30; the PDF gives no hours): one visit of
    # this many minutes on each day the pattern selects, over a term of this many days. ``weekdays`` is Monday to Friday
    # (about 22 visit days in 30), ``daily`` is every day. The patterns are the ones ``app.services.visit_days`` expands. A plan
    # may override the minutes or the day count for one provider kind with ``visit_minutes`` / ``visit_days`` in its
    # ``provider_slots`` entry (data, no code change). Flip CARE_PACKAGE_SLOT_SCHEDULE_CONFIRMED once the owner calls the
    # figure final, so the apps stop calling it provisional.
    CARE_PACKAGE_SLOT_VISIT_MINUTES: int = 240
    CARE_PACKAGE_SLOT_VISIT_DAYS: int = 30
    CARE_PACKAGE_SLOT_PATTERN: Literal["weekdays", "daily"] = "weekdays"
    CARE_PACKAGE_SLOT_SCHEDULE_CONFIRMED: bool = False
    # What time of day (HOME_TIMEZONE, HH:MM) a package slot's daily visit starts. The PDF and the owner give no clock time, so this is
    # a placeholder the owner can change; it is copied into each child booking's recurrence when the slot is created.
    CARE_PACKAGE_SLOT_START_LOCAL: str = "09:00"
    # Monthly rollover (slice 6): month k+1 of a multi-month order is staffed this many days before its first day.
    CARE_PACKAGE_ROLLOVER_LEAD_DAYS: int = 7
    # Renewal (slice 7): the renewal order of a care package is made this many days before its term ends.
    CARE_PACKAGE_RENEWAL_LEAD_DAYS: int = 7
    # A slot nobody fills (design 11, question 6): a month-1 slot still unfilled this many days after its first visit day raises an
    # admin alert (and tells the patient); still unfilled this many days after it, the patient may cancel that position for a refund.
    CARE_PACKAGE_STAFFING_GRACE_DAYS: int = 3
    CARE_PACKAGE_UNFILLED_REFUND_DAYS: int = 14
    # WhatsApp patient channel (Meta Cloud API). See docs/sop/2026-10-06-whatsapp-foundations.md.
    # An empty app secret or verify token makes the webhook refuse every request (fail closed).
    WHATSAPP_PHONE_NUMBER_ID: str = ""
    WHATSAPP_ACCESS_TOKEN: str = ""
    WHATSAPP_APP_SECRET: str = ""
    WHATSAPP_VERIFY_TOKEN: str = ""
    WHATSAPP_GRAPH_URL: str = "https://graph.facebook.com"  # tests and the local e2e point this at a fake
    WHATSAPP_GRAPH_VERSION: str = "v23.0"  # check Meta's changelog before launch; old versions are retired
    WHATSAPP_HTTP_TIMEOUT_SECONDS: float = 5
    WHATSAPP_MAX_SEND_ATTEMPTS: int = 3  # per message, including the first try
    WHATSAPP_RETRY_BACKOFF_SECONDS: float = 0.5  # doubles each retry; Retry-After wins when Meta sends it
    WHATSAPP_POLICY_VERSION: str = "2026-10-01"  # recorded on every consent; bump when the notice changes
    WHATSAPP_PRIVACY_POLICY_URL: str = "https://www.oaklycare.com/privacy"
    # Comma-separated numbers shown in the emergency reply. 112 is the national emergency number; add the
    # state-specific lines only after they are verified (PRD WA-FR-40).
    WHATSAPP_BODY_TTL_SECONDS: int = 21600  # how long a queued message body may wait for a worker (6 h)
    WHATSAPP_EMERGENCY_NUMBERS: str = "112"
    WHATSAPP_SUPPORT_PHONE: str = ""  # optional phone line offered when someone declines consent

    # W2: booking in chat. See docs/sop/2026-10-06-whatsapp-booking.md.
    # The booking Flow (published in Meta's Flow builder from flows/booking.json). Empty = booking in chat is
    # off and "Book a visit" hands over to a person like it did in W1.
    WHATSAPP_BOOKING_FLOW_ID: str = ""
    # Flow data endpoint key (RSA, PEM). The public half is uploaded to Meta with the business public key API.
    # Newlines may be written as the two characters backslash-n so the key fits on one env line.
    WHATSAPP_FLOW_PRIVATE_KEY: str = ""
    WHATSAPP_FLOW_PRIVATE_KEY_PASSPHRASE: str = ""
    WHATSAPP_SERVICE_CITIES: str = "Lagos,Abuja"  # comma-separated; any other city goes to the waitlist (WA-FR-15)
    # Longest visit per service, in hours (WA-FR-13: capped per service). A service not listed gets the default.
    WHATSAPP_SERVICE_MAX_HOURS: str = "nurse:12,caregiver:24,physiotherapist:4,doctor:2,nutritionist:2"
    WHATSAPP_DEFAULT_MAX_HOURS: int = 8
    WHATSAPP_QUOTE_TTL_MINUTES: int = 30  # a quoted price is locked this long (WA-FR-20)
    WHATSAPP_IDLE_EXPIRY_MINUTES: int = 30  # an unfinished booking conversation starts fresh after this (WA-FR-12)
    WHATSAPP_PAYMENT_REMINDER_MINUTES: int = 20  # after the link is sent (WA-FR-24); the link lives 30
    # Cancellation tiers and drop-out timings are not settings: an admin edits them (booking_policies table).
    WHATSAPP_MIN_LEAD_HOURS: int = 2  # the earliest start offered, from now
    WHATSAPP_SLOT_START_HOUR: int = 7  # first and last start time offered (Lagos time), hourly
    WHATSAPP_SLOT_END_HOUR: int = 20
    WHATSAPP_MAX_RECIPIENTS: int = 10  # saved recipients per contact (WA-FR-17)
    WHATSAPP_PAYMENT_RETURN_URL: str = "https://www.oaklycare.com/pay/return"  # becomes the web companion in W4

    # Geocoding of typed WhatsApp addresses (app/services/geocoding.py). Empty = off: a booking with no location
    # pin keeps the city-centre placeholder and is held for an address check.
    GOOGLE_MAPS_API_KEY: Optional[str] = None
    GEOCODING_TIMEOUT_SECONDS: float = 3.0

    # Frontend URL for payment callbacks
    FRONTEND_URL: str = "https://www.oaklycare.com"

    # Gemini AI Configuration
    GEMINI_API_KEY: Optional[str] = None
    GEMINI_MODEL: str = "gemini-3.5-flash"
    # FallGuard v2.0: the optional AI summary of a result. OFF by default: the tier, reasons and recommendations are rule
    # based and never come from a model, and the handover PDF has no step that sends answers to an outside AI service
    # (that is a legal question, E4). When on, the text is returned with ai_review_status PENDING_CLINICIAN_REVIEW.
    FALLGUARD_AI_ADVICE_ENABLED: bool = False
    # FallGuard consent: how many years an assessment is kept. This is the handover PDF's ``retention.assessment_years``; the PDF
    # leaves the value to legal (E4), so this number is a PLACEHOLDER. It is the only source of the years the consent text states
    # ({retention_years}) and is stored on each SERVICE consent row. Change it only together with a new consent text version.
    FALLGUARD_ASSESSMENT_RETENTION_YEARS: int = 7
    # 'Alert my carer' (handover PDF section 6 and 17): at most one alert per patient per this many minutes (PDF default 5), plus a
    # cap on attempts of any outcome per hour so a stuck client cannot hammer the push provider. The next booking only counts as
    # 'next' when it starts within the horizon; a carer booked three weeks out is not someone to ask to 'check on you now'.
    FALLGUARD_CARER_ALERT_MIN_INTERVAL_MINUTES: int = 5
    FALLGUARD_CARER_ALERT_MAX_ATTEMPTS_PER_HOUR: int = 12
    FALLGUARD_CARER_ALERT_NEXT_BOOKING_HORIZON_HOURS: int = 48
    # Server drafts of an in-progress assessment (PDF section 17 'draft.expiry_days'): the encrypted answers are deleted this many
    # days after the last save.
    FALLGUARD_DRAFT_EXPIRY_DAYS: int = 30
    # A clinician's review of a FallGuard tier (``services/fallguard_override``): at most this many overrides per clinician per hour, and
    # per assessment per hour (stops a tier being flipped back and forth).
    FALLGUARD_OVERRIDE_MAX_PER_CLINICIAN_PER_HOUR: int = 20
    FALLGUARD_OVERRIDE_MAX_PER_ASSESSMENT_PER_HOUR: int = 5
    # Medication background check (clinician pack s2): an AI scan of a plan's medicines for drug-drug interactions and dose
    # inconsistencies. OFF by default: switching it on sends medicine names, strengths, doses and frequencies (never the
    # patient's name, date of birth, diagnosis or notes) to an outside AI service, which is the owner's privacy decision. When
    # off nothing leaves the server and no check row is written. Output is advisory text for a clinician and never blocks a save.
    MEDICATION_AI_CHECK_ENABLED: bool = False
    MEDICATION_AI_CHECK_PROVIDER: str = "gemini"

    # AI voice notes (docs/plans/2026-11-07-ai-note-transcription.md section 10). Off until the owner switches it on: the
    # switch is the kill switch too. Every limit has a default so a missing line never stops the app booting.
    VOICE_NOTES_ENABLED: bool = False
    VOICE_NOTE_MODEL: str = "gemini-3.5-flash"  # gemini-2.5-flash answers 404 for our key; audio (m4a, mp3) proven live on this model 2026-11-08, synthetic speech only
    VOICE_NOTE_MIN_SECONDS: int = 2
    VOICE_NOTE_MAX_SECONDS: int = 600
    VOICE_NOTE_MAX_BYTES: int = 12 * 1024 * 1024
    VOICE_NOTE_MAX_PER_BOOKING: int = 20
    VOICE_NOTE_MAX_PER_CAREGIVER_PER_DAY: int = 30
    VOICE_NOTE_DAILY_AUDIO_SECONDS_CAP: int = 36_000  # all users, per UTC day; the owner sets the real budget
    VOICE_NOTE_MAX_CONCURRENT: int = 2  # transcriptions at once, so the shared worker keeps slots for payments and dispatch
    VOICE_NOTE_AUDIO_TTL_SECONDS: int = 1800  # how long the encrypted audio may wait in Redis
    VOICE_NOTE_DRAFT_TTL_HOURS: int = 24
    VOICE_NOTE_RETENTION_DAYS: int = 365  # proposed; the owner and counsel decide
    VOICE_NOTE_POST_VISIT_GRACE_MINUTES: int = 120  # a caregiver may still start a note this long after completing the visit
    VOICE_NOTE_EDIT_WINDOW_HOURS: int = 24  # and may still read, save or delete their notes this long after the visit ended
    # Offline care notes: an entry written on the phone inside its window is still accepted when it syncs late, up to this age (judged by
    # the phone's ``client_created_at``) so a wrong phone clock cannot be used to write into a closed visit; and the phone's clock may
    # run this far ahead of the server before the time is not believed.
    NOTES_OFFLINE_MAX_AGE_HOURS: int = 72
    NOTES_CLIENT_CLOCK_SKEW_MINUTES: int = 10
    VOICE_NOTE_PROVIDER_TIMEOUT_SECONDS: int = 90
    

    # Cloudinary Configuration
    CLOUDINARY_CLOUD_NAME: Optional[str] = None
    CLOUDINARY_API_KEY: Optional[str] = None
    CLOUDINARY_API_SECRET: Optional[str] = None

    # Private file storage (caregiver documents). Must NOT be inside the public /uploads mount;
    # in Docker this is a named volume.
    PRIVATE_UPLOAD_DIR: str = "private_uploads"

    @model_validator(mode="after")
    def _require_paystack_key_in_production(self):
        # An empty key makes webhook HMACs forgeable by anyone; refuse to boot.
        if self.ENVIRONMENT.lower() == "production" and not self.PAYSTACK_SECRET_KEY:
            raise ValueError("PAYSTACK_SECRET_KEY must be set when ENVIRONMENT=production")
        return self

    @model_validator(mode="after")
    def _require_kyc_keys_in_production(self):
        # Caregiver KYC (design 9.3). An empty webhook secret makes the signature forgeable by anyone, an empty secret key means no
        # webhook can ever be confirmed by the pull, and an empty fingerprint key makes the duplicate-identity hash a plain hash of a
        # NIN/BVN. All three are refused at boot. (The app id, public key and widget id are not on this list: an empty one is
        # reported by the client as ``not_configured`` and raises the ops alert, or makes the start endpoint answer 503.)
        if self.ENVIRONMENT.lower() == "production":
            missing = [name for name in ("DOJAH_WEBHOOK_SECRET", "DOJAH_SECRET_KEY", "KYC_FINGERPRINT_KEY", "KYC_WIDGET_PUBLIC_BASE_URL")
                       if not getattr(self, name)]
            if missing:
                raise ValueError(f"{', '.join(missing)} must be set when ENVIRONMENT=production")
        return self

    @model_validator(mode="after")
    def _check_kyc_widget_urls(self):
        # The widget page's public origin (KD2) and the deep link it returns to. Both end up in a page a phone opens, so a wrong value
        # is refused at boot rather than discovered by a caregiver: the origin must be an absolute http(s) origin (https only, and
        # required, in production), and the return link's scheme must be on a fixed allow-list (no open redirect to a web page).
        production = self.ENVIRONMENT.lower() == "production"
        base = self.KYC_WIDGET_PUBLIC_BASE_URL
        if base:
            parts = urlsplit(base)
            schemes = ("https",) if production else ("https", "http")
            if (parts.scheme not in schemes or not parts.hostname or parts.username is not None or parts.password is not None
                    or parts.query or parts.fragment or any(c.isspace() or ord(c) < 32 or c in "\"'<>\\" for c in base)):
                raise ValueError("KYC_WIDGET_PUBLIC_BASE_URL must be an absolute " + ("https" if production else "http(s)")
                                 + " origin without credentials, query or fragment")
        link = self.KYC_RETURN_URL
        allowed = KYC_RETURN_SCHEMES if production else KYC_RETURN_SCHEMES + KYC_RETURN_DEV_SCHEMES
        scheme, sep, rest = link.partition("://")
        if (not sep or scheme not in allowed or not rest or len(link) > 200 or "@" in rest.split("/", 1)[0]
                or any(c.isspace() or ord(c) < 32 or c in "\"'<>\\`" for c in link)):
            raise ValueError("KYC_RETURN_URL must be <scheme>://<path> with a scheme from " + ", ".join(allowed))
        return self

    @model_validator(mode="after")
    def _derive_payment_callback_url(self):
        # An explicit PAYMENT_CALLBACK_URL always wins. Empty, it is this API's own return page on its public origin, the same
        # origin the KYC widget page is served from, so one setting names the API's public address.
        if not self.PAYMENT_CALLBACK_URL.strip():
            base = self.KYC_WIDGET_PUBLIC_BASE_URL.strip().rstrip("/")
            self.PAYMENT_CALLBACK_URL = f"{base}{self.API_V1_STR}/payment/callback" if base else PAYMENT_CALLBACK_FALLBACK
        return self

    @model_validator(mode="after")
    def _pin_paystack_base_url_in_production(self):
        # The secret key goes out as a Bearer token to this URL and its "success" answer is trusted to mark a
        # booking paid, so in production it can only be Paystack. Other environments may point at a fake.
        if self.ENVIRONMENT.lower() == "production" and self.PAYSTACK_BASE_URL.rstrip("/") != "https://api.paystack.co":
            raise ValueError("PAYSTACK_BASE_URL must be https://api.paystack.co when ENVIRONMENT=production")
        return self

    @model_validator(mode="after")
    def _warn_without_trusted_proxies_in_production(self):
        # Behind a reverse proxy every client otherwise shares the proxy's IP, so one attacker
        # could throttle an admin's logins for everyone. Not fatal: a direct deployment is valid.
        if self.ENVIRONMENT.lower() == "production" and not self.TRUSTED_PROXIES:
            logging.getLogger("app.config").warning(
                "TRUSTED_PROXIES is empty with ENVIRONMENT=production: if the API runs behind a "
                "reverse proxy, set it to the proxy CIDR(s) or all clients share one rate-limit IP."
            )
        return self

    class Config:
        case_sensitive = True
        extra = "ignore"
        # OAKLY_ENV_FILE="" disables .env loading (the test suite relies on this so a
        # developer's real .env can never leak into tests).
        env_file = os.environ.get("OAKLY_ENV_FILE", ".env") or None


settings = Settings()