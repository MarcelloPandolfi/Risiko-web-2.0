"""Forms for user authentication, profile editing, and TOTP 2FA management."""

from django import forms
from django.contrib.auth import get_user_model
from django.contrib.auth.forms import UserCreationForm

User = get_user_model()

AVATAR_CHOICES = [
    ('avatar_default.png', 'Recluta (Default)'),
    ('avatar_tank.png', 'Carrarmato'),
    ('avatar_commander.png', 'Comandante'),
    ('avatar_strategist.png', 'Stratega'),
    ('avatar_general.png', 'Generale'),
]


class RegistrationForm(UserCreationForm):
    email = forms.EmailField(
        required=False,
        label='Email (opzionale)',
        widget=forms.EmailInput(attrs={'autocomplete': 'email', 'placeholder': 'nome@esempio.it'}),
    )

    class Meta(UserCreationForm.Meta):
        model = User
        fields = ('username', 'email')


class LoginForm(forms.Form):
    username = forms.CharField(
        max_length=150,
        label='Username',
        widget=forms.TextInput(attrs={'autocomplete': 'username', 'autofocus': True}),
    )
    password = forms.CharField(
        label='Password',
        strip=False,
        widget=forms.PasswordInput(attrs={'autocomplete': 'current-password'}),
    )


class TwoFactorVerifyForm(forms.Form):
    code = forms.CharField(
        max_length=32,
        label='Codice Authenticator (6 cifre) o Codice di Backup',
        widget=forms.TextInput(
            attrs={
                'autocomplete': 'one-time-code',
                'inputmode': 'text',
                'placeholder': '123456 oppure ABCD-EFGH',
                'autofocus': True,
            }
        ),
    )


class TwoFactorSetupForm(forms.Form):
    code = forms.CharField(
        max_length=12,
        label='Codice di conferma a 6 cifre',
        widget=forms.TextInput(
            attrs={
                'autocomplete': 'one-time-code',
                'inputmode': 'numeric',
                'placeholder': '123456',
                'autofocus': True,
            }
        ),
    )


class TwoFactorDisableForm(forms.Form):
    password = forms.CharField(
        label='Password attuale',
        strip=False,
        widget=forms.PasswordInput(attrs={'autocomplete': 'current-password'}),
    )
    code = forms.CharField(
        max_length=32,
        label='Codice 2FA o Codice di Backup',
        widget=forms.TextInput(
            attrs={
                'autocomplete': 'one-time-code',
                'placeholder': '123456 oppure ABCD-EFGH',
            }
        ),
    )


class BackupCodesRegenerateForm(forms.Form):
    password = forms.CharField(
        label='Password attuale',
        strip=False,
        widget=forms.PasswordInput(attrs={'autocomplete': 'current-password'}),
    )


class ProfileUpdateForm(forms.Form):
    email = forms.EmailField(
        required=False,
        label='Email',
        widget=forms.EmailInput(attrs={'autocomplete': 'email'}),
    )
    avatar_icon = forms.ChoiceField(
        choices=AVATAR_CHOICES,
        label='Avatar',
    )
