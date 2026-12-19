from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import Http404, HttpResponseForbidden
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_POST

from GameCore.domain.game_service import GameService
from GameCore.models import (
    ChatMessage,
    GameSession,
    PlayerCard,
    TerritoryAdjacency,
)


def _get_service() -> GameService:
    return GameService()


def _board_url(session_id, selected: str = '', target: str = '') -> str:
    url = reverse('gamecore:match_board', kwargs={'session_id': session_id})
    params = []
    if selected:
        params.append(f'selected={selected}')
    if target:
        params.append(f'target={target}')
    return f'{url}?{"&".join(params)}' if params else url


def _is_session_participant(user, session: GameSession) -> bool:
    """Return True if user is a human player, lobby host, or superuser for session."""
    return bool(
        user.is_authenticated
        and (
            user.is_superuser
            or session.players.filter(user=user, is_bot=False).exists()
            or session.lobby.host_id == user.id
        )
    )


def _resolve_acting_player(request, session: GameSession):
    """Return the active GamePlayer if request.user can act for them, else None."""
    active = session.turno_corrente_player
    if active is None:
        messages.error(request, 'Nessun giocatore attivo in questa partita.')
        return None
    if session.stato == GameSession.Stato.TERMINATA:
        messages.warning(request, 'La partita è già terminata.')
        return None
    if active.is_bot:
        messages.warning(request, 'È il turno di un bot IA: usa il pulsante per eseguire il turno IA.')
        return None
    if not request.user.is_authenticated:
        messages.error(request, 'Devi effettuare il login per compiere azioni di gioco.')
        return None
    if active.user_id != request.user.id and not request.user.is_superuser:
        messages.error(request, f'Non è il tuo turno (tocca a {active}).')
        return None
    return active


def match_board(request, session_id):
    """Main Risk match board view with interactive SVG world map and pure Django forms."""
    session_obj = get_object_or_404(GameSession, pk=session_id)
    service = _get_service()
    try:
        state = service.get_session_state(session_obj.id)
    except GameSession.DoesNotExist as exc:
        raise Http404('Sessione di gioco non trovata.') from exc

    session = state['session']
    players = state['players']
    active_player = state['active_player']
    territories_by_code = state['territories']
    continents = state['continents']
    territory_counts = state['territory_counts']
    troop_counts = state['troop_counts']
    legal_attacks = state['legal_attacks']
    legal_fortifies = state['legal_fortifies']
    valid_card_sets = state['valid_card_sets']
    must_trade_cards = state['must_trade_cards']
    action_log = state['action_log']

    selected_code = request.GET.get('selected', '').strip()
    target_code = request.GET.get('target', '').strip()
    if selected_code not in territories_by_code:
        selected_code = ''
    if target_code not in territories_by_code:
        target_code = ''

    # Determine human player for current user
    human_player = None
    if request.user.is_authenticated:
        for p in players:
            if not p.is_bot and p.user_id == request.user.id:
                human_player = p
                break

    can_act = (
        session.stato in (GameSession.Stato.SETUP, GameSession.Stato.IN_CORSO)
        and active_player is not None
        and not active_player.is_bot
        and request.user.is_authenticated
        and (active_player.user_id == request.user.id or request.user.is_superuser)
    )

    # Determine valid target codes to highlight on SVG when a territory is selected
    target_codes = set()
    if selected_code and can_act:
        if session.fase_turno == GameSession.FaseTurno.ATTACCO:
            target_codes = {
                a['to_code'] for a in legal_attacks if a['from_code'] == selected_code
            }
        elif session.fase_turno == GameSession.FaseTurno.SPOSTAMENTO:
            target_codes = {
                f['to_code'] for f in legal_fortifies if f['from_code'] == selected_code
            }

    # Build 1-to-1 SVG template context for all 42 territories
    map_territories = {}
    for code, ts in territories_by_code.items():
        is_selected = code == selected_code
        is_target = code in target_codes
        if is_target and selected_code:
            select_url = f'?selected={selected_code}&target={code}'
        else:
            select_url = f'?selected={code}'
        map_territories[code] = {
            'id': ts.territory_id,
            'code': code,
            'name': ts.territory.nome,
            'owner_color': ts.owner_player.colore_armata.lower(),
            'owner_name': str(ts.owner_player),
            'troops': ts.armate_presenti,
            'is_selected': is_selected,
            'is_target': is_target,
            'select_url': select_url,
        }

    # Selected territory inspector & neighbors
    selected_state = territories_by_code.get(selected_code)
    selected_neighbors = []
    if selected_state is not None:
        adj_qs = TerritoryAdjacency.objects.filter(
            territory_a=selected_state.territory
        ).select_related('territory_b')
        for adj in adj_qs:
            n_state = territories_by_code.get(adj.territory_b.codice_svg)
            if n_state is not None:
                selected_neighbors.append(n_state)
        selected_neighbors.sort(key=lambda s: s.territory.nome)

    # Own territories for reinforcement dropdown
    own_territories = []
    if active_player is not None:
        own_territories = sorted(
            [ts for ts in territories_by_code.values() if ts.owner_player_id == active_player.id],
            key=lambda s: s.territory.nome,
        )

    # Attack sources & targets
    attack_source_codes = []
    seen_src = set()
    for a in legal_attacks:
        if a['from_code'] not in seen_src:
            seen_src.add(a['from_code'])
            attack_source_codes.append(a['from_code'])
    attackable_sources = [
        territories_by_code[c] for c in attack_source_codes if c in territories_by_code
    ]

    selected_is_attack_source = bool(selected_code and selected_code in seen_src)
    active_attack_source = (
        selected_state
        if selected_is_attack_source
        else (attackable_sources[0] if attackable_sources else None)
    )
    max_attack_dice = (
        min(3, max(1, active_attack_source.armate_presenti - 1))
        if active_attack_source is not None
        else 1
    )
    max_move_troops = (
        max(1, active_attack_source.armate_presenti - 1)
        if active_attack_source is not None
        else 1
    )

    if selected_is_attack_source:
        attack_target_codes = [
            a['to_code'] for a in legal_attacks if a['from_code'] == selected_code
        ]
    else:
        attack_target_codes = list(dict.fromkeys(a['to_code'] for a in legal_attacks))
    attack_targets = [
        territories_by_code[c] for c in attack_target_codes if c in territories_by_code
    ]

    # Fortify sources & targets
    fortify_source_codes = []
    seen_fsrc = set()
    for f in legal_fortifies:
        if f['from_code'] not in seen_fsrc:
            seen_fsrc.add(f['from_code'])
            fortify_source_codes.append(f['from_code'])
    fortify_sources = [
        territories_by_code[c] for c in fortify_source_codes if c in territories_by_code
    ]

    if selected_code and selected_code in seen_fsrc:
        fortify_target_codes = [
            f['to_code'] for f in legal_fortifies if f['from_code'] == selected_code
        ]
    else:
        fortify_target_codes = list(dict.fromkeys(f['to_code'] for f in legal_fortifies))
    fortify_targets = [
        territories_by_code[c] for c in fortify_target_codes if c in territories_by_code
    ]

    # Cards in hand for human player (or active human player for superuser)
    cards_owner = human_player or (active_player if can_act else None)
    player_cards = []
    if cards_owner is not None:
        player_cards = list(
            PlayerCard.objects.filter(
                game_player=cards_owner,
                is_used=False,
            ).select_related('card', 'card__territory')
        )

    # Player summaries for sidebar
    player_summaries = [
        {
            'player': p,
            'territory_count': territory_counts.get(p.id, 0),
            'total_troops': troop_counts.get(p.id, 0),
        }
        for p in players
    ]

    chat_messages = list(
        session.chat_messages.select_related('sender_user').order_by('-timestamp')[:30]
    )
    chat_messages.reverse()

    max_deploy_amount = 0
    if active_player is not None:
        if session.stato == GameSession.Stato.SETUP:
            max_deploy_amount = min(3, active_player.armate_riserva)
        else:
            max_deploy_amount = active_player.armate_riserva

    context = {
        'session': session,
        'current_player': active_player,
        'human_player': human_player,
        'can_act': can_act,
        'continents': continents,
        'map_territories': map_territories,
        'selected_code': selected_code,
        'target_code': target_code,
        'selected_state': selected_state,
        'selected_neighbors': selected_neighbors,
        'own_territories': own_territories,
        'max_deploy_amount': max_deploy_amount,
        'attackable_sources': attackable_sources,
        'attack_targets': attack_targets,
        'legal_attacks': legal_attacks,
        'max_attack_dice': max_attack_dice,
        'max_move_troops': max_move_troops,
        'selected_is_attack_source': selected_is_attack_source,
        'fortify_sources': fortify_sources,
        'fortify_targets': fortify_targets,
        'legal_fortifies': legal_fortifies,
        'player_cards': player_cards,
        'valid_card_sets': valid_card_sets,
        'must_trade_cards': must_trade_cards,
        'player_summaries': player_summaries,
        'action_log': action_log,
        'chat_messages': chat_messages,
    }
    return render(request, 'gamecore/match_board.html', context)


@require_POST
def action_reinforce(request, session_id):
    session = get_object_or_404(GameSession, pk=session_id)
    player = _resolve_acting_player(request, session)
    if player is None:
        return redirect(_board_url(session_id))

    territory_code = request.POST.get('territory_code', '').strip()
    try:
        amount = int(request.POST.get('amount', '1'))
    except ValueError:
        messages.error(request, 'Numero di armate non valido.')
        return redirect(_board_url(session_id, selected=territory_code))

    result = _get_service().place_troops(session.id, player.id, territory_code, count=amount)
    if result.success:
        messages.success(request, f'Posizionate {amount} armate su {territory_code}.')
    else:
        messages.error(request, result.error_message or 'Errore nel posizionamento rinforzi.')
    return redirect(_board_url(session_id, selected=territory_code))


@require_POST
def action_trade_cards(request, session_id):
    session = get_object_or_404(GameSession, pk=session_id)
    player = _resolve_acting_player(request, session)
    if player is None:
        return redirect(_board_url(session_id))

    raw_ids = request.POST.getlist('card_ids')
    try:
        card_ids = [int(cid) for cid in raw_ids]
    except ValueError:
        messages.error(request, 'Selezione carte non valida.')
        return redirect(_board_url(session_id))

    result = _get_service().trade_cards(session.id, player.id, card_ids)
    if result.success:
        added = (
            result.payload.get('added_count')
            or result.payload.get('bonus_armate')
            or result.payload.get('bonus')
        )
        bonus_terrs = result.payload.get('bonus_territories') or []
        if added:
            msg = (
                f'Tris scambiato con successo! (+{added} armate'
                + (f', +2 su {", ".join(bonus_terrs)}' if bonus_terrs else '')
                + ')'
            )
        else:
            msg = 'Tris di carte scambiato!'
        messages.success(request, msg)
    else:
        messages.error(request, result.error_message or 'Combinazione di carte non valida.')
    return redirect(_board_url(session_id))


@require_POST
def action_attack(request, session_id):
    session = get_object_or_404(GameSession, pk=session_id)
    player = _resolve_acting_player(request, session)
    if player is None:
        return redirect(_board_url(session_id))

    from_code = request.POST.get('from_code', '').strip()
    to_code = request.POST.get('to_code', '').strip()
    raw_dice = request.POST.get('num_dice', '').strip()
    raw_move = request.POST.get('move_troops', '').strip()

    dice_count = None
    if raw_dice:
        try:
            dice_count = int(raw_dice)
        except ValueError:
            messages.error(request, 'Numero dadi non valido.')
            return redirect(_board_url(session_id, selected=from_code, target=to_code))

    move_troops = None
    if raw_move:
        try:
            move_troops = int(raw_move)
        except ValueError:
            move_troops = None

    result = _get_service().attack(
        session.id,
        player.id,
        from_code,
        to_code,
        dice_count=dice_count,
        move_troops=move_troops,
    )
    if result.success:
        outcome = result.combat_outcome
        if outcome is not None:
            atk_dice = getattr(outcome, 'attacker_dice', [])
            def_dice = getattr(outcome, 'defender_dice', [])
            atk_loss = getattr(outcome, 'attacker_losses', 0)
            def_loss = getattr(outcome, 'defender_losses', 0)
            conquered = getattr(outcome, 'conquered', False)
            summary = (
                f'Attacco {from_code} -> {to_code}: '
                f'dadi {atk_dice} vs {def_dice} '
                f'(perdite att. {atk_loss}, dif. {def_loss}).'
            )
            if conquered:
                summary += f' Territorio {to_code} CONQUISTATO!'
            messages.success(request, summary)
        else:
            messages.success(request, f'Attacco da {from_code} verso {to_code} eseguito.')
        if result.winner is not None:
            messages.success(request, 'VITTORIA! Hai completato l\'obiettivo della partita!')
    else:
        messages.error(request, result.error_message or 'Attacco non valido.')
    return redirect(_board_url(session_id, selected=from_code))


@require_POST
def action_fortify(request, session_id):
    session = get_object_or_404(GameSession, pk=session_id)
    player = _resolve_acting_player(request, session)
    if player is None:
        return redirect(_board_url(session_id))

    from_code = request.POST.get('from_code', '').strip()
    to_code = request.POST.get('to_code', '').strip()
    try:
        amount = int(request.POST.get('amount', '1'))
    except ValueError:
        messages.error(request, 'Numero di armate non valido.')
        return redirect(_board_url(session_id, selected=from_code, target=to_code))

    result = _get_service().fortify(session.id, player.id, from_code, to_code, count=amount)
    if result.success:
        messages.success(request, f'Spostate {amount} armate da {from_code} a {to_code}.')
    else:
        messages.error(request, result.error_message or 'Spostamento non valido.')
    return redirect(_board_url(session_id))


@require_POST
def action_end_phase(request, session_id):
    session = get_object_or_404(GameSession, pk=session_id)
    player = _resolve_acting_player(request, session)
    if player is None:
        return redirect(_board_url(session_id))

    action = request.POST.get('action', 'end_phase').strip()
    service = _get_service()
    if action == 'end_turn':
        result = service.end_turn(session.id, player.id)
    else:
        result = service.end_phase(session.id, player.id)

    if result.success:
        session.refresh_from_db()
        messages.info(
            request,
            f'Fase aggiornata: {session.get_fase_turno_display()} '
            f'(Turno {session.numero_turno}, giocatore: {session.turno_corrente_player}).',
        )
    else:
        messages.error(request, result.error_message or 'Impossibile avanzare la fase.')
    return redirect(_board_url(session_id))


@login_required
@require_POST
def action_run_ai(request, session_id):
    session = get_object_or_404(GameSession, pk=session_id)
    if not _is_session_participant(request.user, session):
        return HttpResponseForbidden('Non sei un partecipante di questa partita.')

    if session.stato == GameSession.Stato.TERMINATA:
        messages.warning(request, 'La partita è già terminata.')
        return redirect(_board_url(session_id))

    if session.turno_corrente_player is None or not session.turno_corrente_player.is_bot:
        messages.info(request, 'Il giocatore di turno non è un bot IA.')
        return redirect(_board_url(session_id))

    mode = request.POST.get('mode', 'all').strip()
    service = _get_service()
    if mode == 'single':
        results = service.run_ai_turn(session.id)
    else:
        results = service.run_pending_ai_turns(session.id, max_turns=10)

    session.refresh_from_db()
    if session.stato == GameSession.Stato.TERMINATA:
        messages.success(request, f'Partita terminata! Vincitore: {session.winner}.')
    else:
        messages.info(
            request,
            f'IA eseguita ({len(results)} mosse). '
            f'Ora tocca a: {session.turno_corrente_player} (Turno {session.numero_turno}).',
        )
    return redirect(_board_url(session_id))


@login_required
@require_POST
def action_chat(request, session_id):
    session = get_object_or_404(GameSession, pk=session_id)
    if not _is_session_participant(request.user, session):
        return HttpResponseForbidden('Non sei un partecipante di questa partita.')

    testo = request.POST.get('testo', '').strip()
    if testo:
        ChatMessage.objects.create(
            session=session,
            sender_user=request.user,
            testo=testo[:500],
        )
    return redirect(_board_url(session_id))
