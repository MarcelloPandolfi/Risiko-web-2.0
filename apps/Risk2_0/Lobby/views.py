from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import IntegrityError, transaction
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_POST

from .forms import AddBotForm, CreateLobbyForm, JoinByCodeForm, QuickDemoForm
from .models import Lobby, LobbyParticipant


def _launch_match_for_lobby(lobby: Lobby):
    """Create and start a GameSession for the given lobby via GameCore's GameService."""
    from GameCore.domain.game_service import GameService

    service = GameService()
    session = service.start_match(lobby, auto_deploy_initial=True)
    if lobby.stato != Lobby.Stato.IN_CORSO:
        lobby.stato = Lobby.Stato.IN_CORSO
        lobby.save(update_fields=['stato'])
    return session


def _get_match_board_url(session) -> str:
    """Resolve the URL for the match board view."""
    return reverse('gamecore:match_board', kwargs={'session_id': session.id})


def home(request):
    query = request.GET.get('q', '').strip()
    lobbies = (
        Lobby.objects.filter(stato__in=[Lobby.Stato.IN_ATTESA, Lobby.Stato.PIENA])
        .select_related('host')
        .prefetch_related('participants')
    )
    if query:
        lobbies = lobbies.filter(nome_stanza__icontains=query)

    active_matches = []
    if request.user.is_authenticated:
        active_matches = list(
            Lobby.objects.filter(
                stato=Lobby.Stato.IN_CORSO,
                participants__user=request.user,
            )
            .select_related('host', 'game_session')
            .distinct()
        )

    context = {
        'lobbies': lobbies,
        'active_matches': active_matches,
        'query': query,
        'join_code_form': JoinByCodeForm(),
        'quick_demo_form': QuickDemoForm(),
    }
    return render(request, 'lobby/home.html', context)


@login_required
def create_lobby(request):
    if request.method == 'POST':
        form = CreateLobbyForm(request.POST)
        if form.is_valid():
            cd = form.cleaned_data
            with transaction.atomic():
                lobby = Lobby.objects.create(
                    nome_stanza=cd['nome_stanza'],
                    codice_entrata=Lobby.generate_join_code(),
                    host=request.user,
                    max_giocatori=cd['max_giocatori'],
                    num_bot=cd['num_bot'],
                    modalita=cd['modalita'],
                    stato=Lobby.Stato.IN_ATTESA,
                )
                LobbyParticipant.objects.create(
                    lobby=lobby,
                    user=request.user,
                    is_bot=False,
                    colore_armata=cd['colore_armata'],
                    is_ready=True,
                )
                for _ in range(cd['num_bot']):
                    next_color = lobby.next_available_color()
                    LobbyParticipant.objects.create(
                        lobby=lobby,
                        user=None,
                        is_bot=True,
                        bot_difficulty=cd['bot_difficulty'],
                        colore_armata=next_color,
                        is_ready=True,
                    )
                lobby.refresh_status()
            messages.success(
                request,
                f'Lobby "{lobby.nome_stanza}" creata! Codice entrata: {lobby.codice_entrata}.',
            )
            return redirect('lobby:detail', lobby_id=lobby.id)
    else:
        form = CreateLobbyForm()

    return render(request, 'lobby/create.html', {'form': form})


@login_required
@require_POST
def quick_demo_match(request):
    """One-click shortcut to create a lobby vs AI bots and start the match immediately."""
    form = QuickDemoForm(request.POST)
    if form.is_valid():
        num_bot = form.cleaned_data['num_bot']
        bot_difficulty = form.cleaned_data['bot_difficulty']
        modalita = form.cleaned_data['modalita']
    else:
        num_bot = 2
        bot_difficulty = LobbyParticipant.BotDifficulty.MEDIO
        modalita = Lobby.Modalita.CONQUISTA_TUTTO

    num_bot = min(5, max(1, num_bot))

    try:
        from GameCore.domain.game_service import GameService

        service = GameService()
        session = service.create_match(
            host_user=request.user,
            num_bots=num_bot,
            bot_difficulty=bot_difficulty,
            modalita=modalita,
            auto_deploy_initial=True,
            room_name=f'Demo vs AI ({request.user.username})',
        )
    except Exception as exc:
        messages.error(request, f'Impossibile avviare la partita demo: {exc}')
        return redirect('lobby:home')

    messages.success(request, 'Partita Demo vs AI avviata! Buona conquista!')
    return redirect(_get_match_board_url(session))


@login_required
@require_POST
def join_by_code(request):
    form = JoinByCodeForm(request.POST)
    if not form.is_valid():
        messages.error(request, 'Inserisci un codice stanza valido.')
        return redirect('lobby:home')

    code = form.cleaned_data['codice_entrata']
    lobby_id = (
        Lobby.objects.filter(codice_entrata__iexact=code)
        .values_list('id', flat=True)
        .first()
    )
    if not lobby_id:
        messages.error(request, f'Nessuna stanza trovata con il codice "{code}".')
        return redirect('lobby:home')

    try:
        with transaction.atomic():
            lobby = Lobby.objects.select_for_update().get(pk=lobby_id)
            if lobby.participants.filter(user=request.user).exists():
                return redirect('lobby:detail', lobby_id=lobby.id)

            if lobby.stato != Lobby.Stato.IN_ATTESA or lobby.is_full:
                messages.warning(request, 'La stanza non e disponibile per nuovi giocatori.')
                return redirect('lobby:detail', lobby_id=lobby.id)

            LobbyParticipant.objects.create(
                lobby=lobby,
                user=request.user,
                is_bot=False,
                colore_armata=lobby.next_available_color(),
                is_ready=False,
            )
            lobby.refresh_status()
            nome_stanza = lobby.nome_stanza
    except Lobby.DoesNotExist:
        messages.error(request, f'Nessuna stanza trovata con il codice "{code}".')
        return redirect('lobby:home')
    except IntegrityError:
        messages.error(request, 'Impossibile entrare nella stanza per un conflitto concorrente. Riprova.')
        return redirect('lobby:detail', lobby_id=lobby_id)

    messages.success(request, f'Sei entrato nella stanza "{nome_stanza}".')
    return redirect('lobby:detail', lobby_id=lobby_id)


def lobby_detail(request, lobby_id):
    lobby = get_object_or_404(
        Lobby.objects.select_related('host').prefetch_related('participants__user'),
        pk=lobby_id,
    )
    participants = list(lobby.participants.all())
    current_participant = None
    if request.user.is_authenticated:
        for p in participants:
            if not p.is_bot and p.user_id == request.user.id:
                current_participant = p
                break

    game_session = getattr(lobby, 'game_session', None)
    match_board_url = _get_match_board_url(game_session) if game_session else None

    context = {
        'lobby': lobby,
        'participants': participants,
        'current_participant': current_participant,
        'is_host': request.user.is_authenticated and lobby.host_id == request.user.id,
        'can_join': (
            request.user.is_authenticated
            and current_participant is None
            and lobby.stato == Lobby.Stato.IN_ATTESA
            and not lobby.is_full
        ),
        'can_add_bot': (
            request.user.is_authenticated
            and lobby.host_id == request.user.id
            and lobby.stato in (Lobby.Stato.IN_ATTESA, Lobby.Stato.PIENA)
            and not lobby.is_full
            and lobby.participants.filter(is_bot=True).count() < lobby.max_giocatori - 1
        ),
        'can_start': (
            request.user.is_authenticated
            and lobby.host_id == request.user.id
            and lobby.can_start()
        ),
        'available_colors': lobby.available_colors(),
        'add_bot_form': AddBotForm(),
        'game_session': game_session,
        'match_board_url': match_board_url,
    }
    return render(request, 'lobby/detail.html', context)


@login_required
@require_POST
def join_lobby(request, lobby_id):
    try:
        with transaction.atomic():
            lobby = get_object_or_404(Lobby.objects.select_for_update(), pk=lobby_id)
            if lobby.participants.filter(user=request.user).exists():
                messages.info(request, 'Sei gia in questa stanza.')
                return redirect('lobby:detail', lobby_id=lobby.id)

            if lobby.stato != Lobby.Stato.IN_ATTESA or lobby.is_full:
                messages.error(request, 'Impossibile entrare: la stanza e piena o gia avviata.')
                return redirect('lobby:detail', lobby_id=lobby.id)

            LobbyParticipant.objects.create(
                lobby=lobby,
                user=request.user,
                is_bot=False,
                colore_armata=lobby.next_available_color(),
                is_ready=False,
            )
            lobby.refresh_status()
            nome_stanza = lobby.nome_stanza
    except IntegrityError:
        messages.error(request, 'Impossibile entrare nella stanza per un conflitto concorrente. Riprova.')
        return redirect('lobby:detail', lobby_id=lobby_id)

    messages.success(request, f'Sei entrato nella stanza "{nome_stanza}".')
    return redirect('lobby:detail', lobby_id=lobby_id)


@login_required
@require_POST
def leave_lobby(request, lobby_id):
    try:
        with transaction.atomic():
            lobby = get_object_or_404(Lobby.objects.select_for_update(), pk=lobby_id)
            if lobby.stato == Lobby.Stato.IN_CORSO:
                messages.error(request, 'Non puoi abbandonare una lobby con partita gia in corso.')
                return redirect('lobby:detail', lobby_id=lobby.id)

            participant = lobby.participants.filter(user=request.user, is_bot=False).first()
            if not participant:
                messages.warning(request, 'Non fai parte di questa stanza.')
                return redirect('lobby:home')

            participant.delete()
            if lobby.host_id == request.user.id:
                next_human = lobby.participants.filter(is_bot=False).first()
                if next_human and next_human.user:
                    lobby.host = next_human.user
                    lobby.save(update_fields=['host'])
                    lobby.refresh_status()
                else:
                    lobby.stato = Lobby.Stato.CHIUSA
                    lobby.save(update_fields=['stato'])
                    messages.info(request, f'Stanza "{lobby.nome_stanza}" chiusa.')
                    return redirect('lobby:home')
            else:
                lobby.refresh_status()
            nome_stanza = lobby.nome_stanza
    except IntegrityError:
        messages.error(request, 'Errore durante l\'uscita dalla stanza. Riprova.')
        return redirect('lobby:detail', lobby_id=lobby_id)

    messages.info(request, f'Hai lasciato la stanza "{nome_stanza}".')
    return redirect('lobby:home')


@login_required
@require_POST
def toggle_ready_or_color(request, lobby_id):
    new_color = request.POST.get('colore_armata')
    valid_colors = {c for c, _ in LobbyParticipant.ColoreArmata.choices}

    try:
        with transaction.atomic():
            lobby = get_object_or_404(Lobby.objects.select_for_update(), pk=lobby_id)
            if lobby.stato not in (Lobby.Stato.IN_ATTESA, Lobby.Stato.PIENA):
                messages.error(request, 'La stanza non e piu modificabile.')
                return redirect('lobby:detail', lobby_id=lobby.id)

            participant = lobby.participants.filter(user=request.user, is_bot=False).first()
            if not participant:
                messages.error(request, 'Non fai parte di questa stanza.')
                return redirect('lobby:detail', lobby_id=lobby.id)

            if new_color:
                if new_color in valid_colors and new_color != participant.colore_armata:
                    if new_color in lobby.available_colors():
                        participant.colore_armata = new_color
                        participant.save(update_fields=['colore_armata'])
                        messages.success(
                            request,
                            f'Colore armata aggiornato a {participant.get_colore_armata_display()}.',
                        )
                    else:
                        messages.error(request, 'Colore gia occupato da un altro giocatore.')
            else:
                participant.is_ready = not participant.is_ready
                participant.save(update_fields=['is_ready'])
    except IntegrityError:
        messages.error(request, 'Colore gia occupato da un altro giocatore. Riprova.')

    return redirect('lobby:detail', lobby_id=lobby_id)


@login_required
@require_POST
def add_bot(request, lobby_id):
    form = AddBotForm(request.POST)
    difficulty = (
        form.cleaned_data['bot_difficulty']
        if form.is_valid()
        else LobbyParticipant.BotDifficulty.MEDIO
    )

    try:
        with transaction.atomic():
            lobby = get_object_or_404(Lobby.objects.select_for_update(), pk=lobby_id)
            if lobby.host_id != request.user.id:
                messages.error(request, 'Solo l\'host puo aggiungere Bot AI.')
                return redirect('lobby:detail', lobby_id=lobby.id)

            if lobby.stato not in (Lobby.Stato.IN_ATTESA, Lobby.Stato.PIENA) or lobby.is_full:
                messages.error(request, 'Impossibile aggiungere un Bot AI: stanza piena o gia avviata.')
                return redirect('lobby:detail', lobby_id=lobby.id)

            if lobby.participants.filter(is_bot=True).count() >= lobby.max_giocatori - 1:
                messages.error(request, 'Raggiunto il numero massimo di Bot AI per questa stanza.')
                return redirect('lobby:detail', lobby_id=lobby.id)

            LobbyParticipant.objects.create(
                lobby=lobby,
                user=None,
                is_bot=True,
                bot_difficulty=difficulty,
                colore_armata=lobby.next_available_color(),
                is_ready=True,
            )
            lobby.refresh_status()
    except IntegrityError:
        messages.error(request, 'Impossibile aggiungere il Bot AI per un conflitto concorrente. Riprova.')
        return redirect('lobby:detail', lobby_id=lobby_id)

    messages.success(request, f'Bot AI ({difficulty}) aggiunto alla stanza.')
    return redirect('lobby:detail', lobby_id=lobby_id)


@login_required
@require_POST
def remove_bot(request, lobby_id, participant_id):
    try:
        with transaction.atomic():
            lobby = get_object_or_404(Lobby.objects.select_for_update(), pk=lobby_id)
            if lobby.host_id != request.user.id:
                messages.error(request, 'Solo l\'host puo rimuovere Bot AI.')
                return redirect('lobby:detail', lobby_id=lobby.id)

            if lobby.stato not in (Lobby.Stato.IN_ATTESA, Lobby.Stato.PIENA):
                messages.error(request, 'Non puoi modificare i Bot di una partita gia avviata.')
                return redirect('lobby:detail', lobby_id=lobby.id)

            bot = get_object_or_404(LobbyParticipant, pk=participant_id, lobby=lobby, is_bot=True)
            bot.delete()
            lobby.refresh_status()
    except IntegrityError:
        messages.error(request, 'Errore durante la rimozione del Bot AI. Riprova.')
        return redirect('lobby:detail', lobby_id=lobby_id)

    messages.info(request, 'Bot AI rimosso dalla stanza.')
    return redirect('lobby:detail', lobby_id=lobby_id)


@login_required
@require_POST
def start_match(request, lobby_id):
    try:
        with transaction.atomic():
            lobby = get_object_or_404(Lobby.objects.select_for_update(), pk=lobby_id)
            if lobby.host_id != request.user.id:
                messages.error(request, 'Solo l\'host puo avviare la partita.')
                return redirect('lobby:detail', lobby_id=lobby.id)

            if lobby.stato == Lobby.Stato.IN_CORSO and hasattr(lobby, 'game_session'):
                return redirect(_get_match_board_url(lobby.game_session))

            if not lobby.can_start():
                if lobby.participants.filter(is_bot=False, is_ready=False).exists():
                    messages.error(
                        request,
                        'Tutti i giocatori umani devono essere "Pronti" prima di avviare la partita.',
                    )
                else:
                    messages.error(
                        request,
                        'Servono almeno 2 partecipanti (e almeno 1 giocatore umano) per avviare la partita.',
                    )
                return redirect('lobby:detail', lobby_id=lobby.id)

            session = _launch_match_for_lobby(lobby)
    except IntegrityError:
        messages.error(request, 'Conflitto concorrente durante l\'avvio della partita. Riprova.')
        return redirect('lobby:detail', lobby_id=lobby_id)
    except Exception as exc:
        messages.error(request, f'Errore avvio partita: {exc}')
        return redirect('lobby:detail', lobby_id=lobby_id)

    messages.success(request, 'Partita avviata!')
    return redirect(_get_match_board_url(session))


@login_required
@require_POST
def close_lobby(request, lobby_id):
    try:
        with transaction.atomic():
            lobby = get_object_or_404(Lobby.objects.select_for_update(), pk=lobby_id)
            if lobby.host_id != request.user.id:
                messages.error(request, 'Solo l\'host puo chiudere la stanza.')
                return redirect('lobby:detail', lobby_id=lobby.id)

            if lobby.stato == Lobby.Stato.IN_CORSO:
                messages.error(request, 'Non puoi chiudere una stanza con partita in corso.')
                return redirect('lobby:detail', lobby_id=lobby.id)

            lobby.stato = Lobby.Stato.CHIUSA
            lobby.save(update_fields=['stato'])
            nome_stanza = lobby.nome_stanza
    except IntegrityError:
        messages.error(request, 'Errore durante la chiusura della stanza. Riprova.')
        return redirect('lobby:detail', lobby_id=lobby_id)

    messages.info(request, f'Stanza "{nome_stanza}" chiusa.')
    return redirect('lobby:home')
