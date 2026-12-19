"""Views for authentication, user profile, leaderboard, and RFC 6238 TOTP 2FA."""

import time

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import authenticate, get_user_model
from django.contrib.auth import login as auth_login
from django.contrib.auth import logout as auth_logout
from django.contrib.auth.decorators import login_required
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme

from .forms import (
    BackupCodesRegenerateForm,
    LoginForm,
    ProfileUpdateForm,
    RegistrationForm,
    TwoFactorDisableForm,
    TwoFactorSetupForm,
    TwoFactorVerifyForm,
)
from .models import MatchResult, UserProfile, get_or_create_profile
from .totp import (
    DEFAULT_ISSUER,
    format_secret_for_display,
    generate_secret,
    get_provisioning_uri,
    verify_totp,
)

User = get_user_model()

SESSION_PRE_2FA_USER_ID = 'pre_2fa_user_id'
SESSION_PRE_2FA_BACKEND = 'pre_2fa_backend'
SESSION_PRE_2FA_NEXT = 'pre_2fa_next'
SESSION_PRE_2FA_STARTED_AT = 'pre_2fa_started_at'
SESSION_PRE_2FA_ATTEMPTS = 'pre_2fa_attempts'
SESSION_PENDING_TOTP_SECRET = 'pending_totp_secret'

PRE_2FA_TTL_SECONDS = 300
PRE_2FA_MAX_ATTEMPTS = 5


def _get_safe_redirect_url(request, candidate: str | None, fallback: str = '/') -> str:
    if candidate and url_has_allowed_host_and_scheme(
        url=candidate,
        allowed_hosts={request.get_host()},
        require_https=request.is_secure(),
    ):
        return candidate
    return fallback


def _default_login_redirect() -> str:
    target = getattr(settings, 'LOGIN_REDIRECT_URL', '') or '/'
    if target.startswith('/'):
        return target
    try:
        return reverse(target)
    except Exception:
        return '/'


def _default_logout_redirect() -> str:
    target = getattr(settings, 'LOGOUT_REDIRECT_URL', '') or '/'
    if target.startswith('/'):
        return target
    try:
        return reverse(target)
    except Exception:
        return '/'


def _clear_pre_2fa_session(request) -> None:
    for key in (
        SESSION_PRE_2FA_USER_ID,
        SESSION_PRE_2FA_BACKEND,
        SESSION_PRE_2FA_NEXT,
        SESSION_PRE_2FA_STARTED_AT,
        SESSION_PRE_2FA_ATTEMPTS,
    ):
        request.session.pop(key, None)


def register_view(request):
    if request.user.is_authenticated:
        return redirect('accounts:profile')

    if request.method == 'POST':
        form = RegistrationForm(request.POST)
        if form.is_valid():
            user = form.save()
            get_or_create_profile(user)
            auth_login(request, user)
            messages.success(request, f'Benvenuto, {user.username}! Account creato con successo.')
            return redirect('accounts:profile')
    else:
        form = RegistrationForm()

    return render(request, 'accounts/register.html', {'form': form})


def login_view(request):
    if request.user.is_authenticated:
        return redirect(_default_login_redirect())

    next_url = request.POST.get('next') or request.GET.get('next') or ''

    if request.method == 'GET':
        _clear_pre_2fa_session(request)
        form = LoginForm()
    else:
        form = LoginForm(request.POST)
        if form.is_valid():
            username = form.cleaned_data['username']
            password = form.cleaned_data['password']
            user = authenticate(request, username=username, password=password)
            if user is None:
                form.add_error(None, 'Credenziali non valide. Controlla username e password.')
            elif not user.is_active:
                form.add_error(None, 'Questo account è disattivato.')
            else:
                profile = get_or_create_profile(user)
                safe_next = _get_safe_redirect_url(
                    request, next_url, fallback=_default_login_redirect()
                )
                if profile.totp_enabled and profile.totp_secret:
                    request.session[SESSION_PRE_2FA_USER_ID] = user.pk
                    request.session[SESSION_PRE_2FA_BACKEND] = getattr(
                        user,
                        'backend',
                        'django.contrib.auth.backends.ModelBackend',
                    )
                    request.session[SESSION_PRE_2FA_NEXT] = safe_next
                    request.session[SESSION_PRE_2FA_STARTED_AT] = int(time.time())
                    request.session[SESSION_PRE_2FA_ATTEMPTS] = 0
                    return redirect('accounts:verify_2fa')

                auth_login(request, user)
                messages.success(request, f'Accesso effettuato come {user.username}.')
                return redirect(safe_next)

    return render(request, 'accounts/login.html', {'form': form, 'next': next_url})


def verify_2fa_view(request):
    if request.user.is_authenticated:
        return redirect(_default_login_redirect())

    user_id = request.session.get(SESSION_PRE_2FA_USER_ID)
    if not user_id:
        return redirect('accounts:login')

    started_at = request.session.get(SESSION_PRE_2FA_STARTED_AT)
    if started_at is None or (time.time() - started_at) > PRE_2FA_TTL_SECONDS:
        _clear_pre_2fa_session(request)
        messages.error(request, 'Sessione di verifica 2FA scaduta. Effettua nuovamente il login.')
        return redirect('accounts:login')

    if request.session.get(SESSION_PRE_2FA_ATTEMPTS, 0) >= PRE_2FA_MAX_ATTEMPTS:
        _clear_pre_2fa_session(request)
        messages.error(request, 'Troppi tentativi 2FA falliti. Effettua nuovamente il login.')
        return redirect('accounts:login')

    user = User.objects.filter(pk=user_id, is_active=True).first()
    if user is None:
        _clear_pre_2fa_session(request)
        return redirect('accounts:login')

    profile = get_or_create_profile(user)
    if not profile.totp_enabled or not profile.totp_secret:
        _clear_pre_2fa_session(request)
        return redirect('accounts:login')

    if request.method == 'POST':
        form = TwoFactorVerifyForm(request.POST)
        if form.is_valid():
            code = form.cleaned_data['code']
            is_valid, used_backup = profile.verify_2fa_code(code)
            if is_valid:
                backend = request.session.get(
                    SESSION_PRE_2FA_BACKEND,
                    'django.contrib.auth.backends.ModelBackend',
                )
                next_url = request.session.get(SESSION_PRE_2FA_NEXT)
                _clear_pre_2fa_session(request)
                auth_login(request, user, backend=backend)
                if used_backup:
                    messages.warning(
                        request,
                        f'Accesso completato con codice di backup. Codici rimanenti: '
                        f'{profile.remaining_backup_codes_count}.',
                    )
                else:
                    messages.success(request, f'Verifica 2FA completata. Benvenuto, {user.username}!')
                safe_next = _get_safe_redirect_url(
                    request, next_url, fallback=_default_login_redirect()
                )
                return redirect(safe_next)

            attempts = int(request.session.get(SESSION_PRE_2FA_ATTEMPTS, 0)) + 1
            request.session[SESSION_PRE_2FA_ATTEMPTS] = attempts
            if attempts >= PRE_2FA_MAX_ATTEMPTS:
                _clear_pre_2fa_session(request)
                messages.error(request, 'Troppi tentativi 2FA falliti. Effettua nuovamente il login.')
                return redirect('accounts:login')
            form.add_error('code', 'Codice 2FA o codice di backup non valido.')
    else:
        form = TwoFactorVerifyForm()

    return render(
        request,
        'accounts/2fa_verify.html',
        {
            'form': form,
            'pending_username': user.username,
        },
    )


def logout_view(request):
    if request.method == 'POST':
        _clear_pre_2fa_session(request)
        request.session.pop(SESSION_PENDING_TOTP_SECRET, None)
        auth_logout(request)
        messages.info(request, 'Logout effettuato con successo.')
        return redirect(_default_logout_redirect())

    if not request.user.is_authenticated:
        return redirect(_default_logout_redirect())
    return render(request, 'accounts/logout_confirm.html')


@login_required
def profile_view(request):
    profile = get_or_create_profile(request.user)

    if request.method == 'POST':
        form = ProfileUpdateForm(request.POST)
        if form.is_valid():
            request.user.email = form.cleaned_data['email']
            request.user.save(update_fields=['email'])
            profile.avatar_icon = form.cleaned_data['avatar_icon']
            profile.save(update_fields=['avatar_icon', 'updated_at'])
            messages.success(request, 'Profilo aggiornato con successo.')
            return redirect('accounts:profile')
    else:
        form = ProfileUpdateForm(
            initial={
                'email': request.user.email,
                'avatar_icon': profile.avatar_icon,
            }
        )

    recent_matches = (
        MatchResult.objects.filter(user=request.user)
        .select_related('session')
        .order_by('-recorded_at')[:10]
    )

    return render(
        request,
        'accounts/profile.html',
        {
            'profile': profile,
            'form': form,
            'recent_matches': recent_matches,
        },
    )


def leaderboard_view(request):
    profiles = (
        UserProfile.objects.select_related('user', 'rank_tier')
        .order_by('-lp_points', '-wins', 'user__username')[:50]
    )
    return render(request, 'accounts/leaderboard.html', {'profiles': profiles})


@login_required
def setup_2fa_view(request):
    profile = get_or_create_profile(request.user)
    if profile.totp_enabled:
        messages.info(request, 'La verifica in due passaggi (2FA) è già attiva sul tuo account.')
        return redirect('accounts:profile')

    pending_secret = request.session.get(SESSION_PENDING_TOTP_SECRET)
    if not pending_secret:
        pending_secret = generate_secret()
        request.session[SESSION_PENDING_TOTP_SECRET] = pending_secret

    if request.method == 'POST':
        form = TwoFactorSetupForm(request.POST)
        if form.is_valid():
            code = form.cleaned_data['code']
            if verify_totp(pending_secret, code):
                backup_codes = profile.enable_2fa(pending_secret)
                request.session.pop(SESSION_PENDING_TOTP_SECRET, None)
                messages.success(request, 'Autenticazione a due fattori (2FA) attivata con successo!')
                return render(
                    request,
                    'accounts/2fa_backup_codes.html',
                    {
                        'profile': profile,
                        'backup_codes': backup_codes,
                        'just_enabled': True,
                    },
                )
            form.add_error(
                'code',
                "Codice TOTP non valido. Verifica l'orario del dispositivo e riprova.",
            )
    else:
        form = TwoFactorSetupForm()

    provisioning_uri = get_provisioning_uri(
        secret=pending_secret,
        account_name=request.user.username,
        issuer=DEFAULT_ISSUER,
    )

    return render(
        request,
        'accounts/2fa_setup.html',
        {
            'form': form,
            'secret': pending_secret,
            'formatted_secret': format_secret_for_display(pending_secret),
            'provisioning_uri': provisioning_uri,
            'issuer': DEFAULT_ISSUER,
        },
    )


@login_required
def disable_2fa_view(request):
    profile = get_or_create_profile(request.user)
    if not profile.totp_enabled:
        messages.info(request, 'La 2FA non è attiva sul tuo account.')
        return redirect('accounts:profile')

    if request.method == 'POST':
        form = TwoFactorDisableForm(request.POST)
        if form.is_valid():
            password = form.cleaned_data['password']
            code = form.cleaned_data['code']
            if not request.user.check_password(password):
                form.add_error('password', 'Password non corretta.')
            else:
                is_valid, _ = profile.verify_2fa_code(code)
                if not is_valid:
                    form.add_error('code', 'Codice 2FA o codice di backup non valido.')
                else:
                    profile.disable_2fa()
                    messages.success(request, 'Autenticazione a due fattori (2FA) disattivata.')
                    return redirect('accounts:profile')
    else:
        form = TwoFactorDisableForm()

    return render(request, 'accounts/2fa_disable.html', {'form': form, 'profile': profile})


@login_required
def backup_codes_view(request):
    profile = get_or_create_profile(request.user)
    if not profile.totp_enabled:
        messages.info(request, 'Attiva prima la 2FA per gestire i codici di backup.')
        return redirect('accounts:setup_2fa')

    if request.method == 'POST':
        form = BackupCodesRegenerateForm(request.POST)
        if form.is_valid():
            password = form.cleaned_data['password']
            if not request.user.check_password(password):
                form.add_error('password', 'Password non corretta.')
            else:
                backup_codes = profile.regenerate_backup_codes()
                messages.success(request, 'Nuovi codici di backup generati. Quelli precedenti non sono più validi.')
                return render(
                    request,
                    'accounts/2fa_backup_codes.html',
                    {
                        'profile': profile,
                        'backup_codes': backup_codes,
                        'regenerated': True,
                    },
                )
    else:
        form = BackupCodesRegenerateForm()

    return render(
        request,
        'accounts/2fa_backup_codes.html',
        {
            'profile': profile,
            'form': form,
            'backup_codes': None,
        },
    )
