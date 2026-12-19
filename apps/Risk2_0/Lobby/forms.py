from django import forms

from .models import Lobby, LobbyParticipant


class CreateLobbyForm(forms.Form):
    nome_stanza = forms.CharField(
        max_length=100,
        label='Nome stanza',
        widget=forms.TextInput(attrs={'placeholder': 'Es. Partita Serale'}),
    )
    modalita = forms.ChoiceField(
        choices=Lobby.Modalita.choices,
        initial=Lobby.Modalita.CONQUISTA_TUTTO,
        label='Modalita di gioco',
    )
    max_giocatori = forms.IntegerField(
        min_value=2,
        max_value=6,
        initial=4,
        label='Numero massimo giocatori (2-6)',
    )
    num_bot = forms.IntegerField(
        min_value=0,
        max_value=5,
        initial=2,
        label='Numero di Bot AI iniziali',
    )
    bot_difficulty = forms.ChoiceField(
        choices=LobbyParticipant.BotDifficulty.choices,
        initial=LobbyParticipant.BotDifficulty.MEDIO,
        label='Difficolta / Strategia AI',
    )
    colore_armata = forms.ChoiceField(
        choices=LobbyParticipant.ColoreArmata.choices,
        initial=LobbyParticipant.ColoreArmata.ROSSO,
        label='Colore armata',
    )

    def clean(self):
        cleaned_data = super().clean()
        max_g = cleaned_data.get('max_giocatori')
        num_bot = cleaned_data.get('num_bot')
        if max_g is not None and num_bot is not None:
            if num_bot >= max_g:
                self.add_error(
                    'num_bot',
                    'Il numero di Bot AI deve essere minore del numero massimo di giocatori.',
                )
        return cleaned_data


class AddBotForm(forms.Form):
    bot_difficulty = forms.ChoiceField(
        choices=LobbyParticipant.BotDifficulty.choices,
        initial=LobbyParticipant.BotDifficulty.MEDIO,
        label='Difficolta AI',
    )


class JoinByCodeForm(forms.Form):
    codice_entrata = forms.CharField(
        max_length=12,
        label='Codice stanza',
        widget=forms.TextInput(attrs={'placeholder': 'Es. A1B2C3'}),
    )

    def clean_codice_entrata(self):
        return self.cleaned_data['codice_entrata'].strip().upper()


class QuickDemoForm(forms.Form):
    num_bot = forms.IntegerField(
        min_value=1,
        max_value=5,
        initial=2,
        required=False,
        label='Bot AI',
    )
    bot_difficulty = forms.ChoiceField(
        choices=LobbyParticipant.BotDifficulty.choices,
        initial=LobbyParticipant.BotDifficulty.MEDIO,
        required=False,
        label='Difficolta AI',
    )
    modalita = forms.ChoiceField(
        choices=Lobby.Modalita.choices,
        initial=Lobby.Modalita.CONQUISTA_TUTTO,
        required=False,
        label='Modalita',
    )

    def clean_num_bot(self):
        val = self.cleaned_data.get('num_bot')
        return val if val is not None else 2

    def clean_bot_difficulty(self):
        return self.cleaned_data.get('bot_difficulty') or LobbyParticipant.BotDifficulty.MEDIO

    def clean_modalita(self):
        return self.cleaned_data.get('modalita') or Lobby.Modalita.CONQUISTA_TUTTO
