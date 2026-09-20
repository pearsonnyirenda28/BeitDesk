from .models import Ticket
from django.conf import settings
from django.utils import timezone


def global_stats(request):
    """Inject sidebar stats and push key into all templates."""
    if not request.user.is_authenticated:
        return {'PUSH_PUBLIC_KEY': getattr(settings, 'PUSH_PUBLIC_KEY', '')}
    try:
        open_tickets = Ticket.objects.filter(status__in=['open','in_progress']).count()
        critical = Ticket.objects.filter(
            status__in=['open','in_progress'], priority='critical').count()
    except Exception:
        open_tickets = 0
        critical = 0

    active_calls = 0
    try:
        from voip.models import VoIPCall
        active_calls = VoIPCall.objects.filter(status__in=['RINGING','ACTIVE']).count()
    except Exception:
        pass

    return {
        'sidebar_open_tickets': open_tickets,
        'sidebar_active_calls': active_calls,
        'sidebar_critical':     critical,
        'PUSH_PUBLIC_KEY':      getattr(settings, 'PUSH_PUBLIC_KEY', ''),
        'today':                timezone.now().date(),
    }
