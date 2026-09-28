"""
BeitDesk Notification Service
==============================
Two delivery mechanisms work together:

1. WebSocket (instant, while browser is open)
   Uses Django Channels channel layer to push to ws://host/ws/notifications/
   The consumer delivers it to the connected browser immediately.

2. VAPID Web Push (background, even when browser is closed)
   Uses pywebpush to send OS-level push notifications via the browser's
   push service (Chrome, Edge, Firefox).

3. PendingNotification (queue for offline users)
   Stored in DB, flushed to WebSocket when user reconnects.

4. Email (fallback for important events)
   Used for ticket assignments when push fails.
"""
import json
import logging
from django.conf import settings

logger = logging.getLogger(__name__)


# ── WebSocket push via channel layer ─────────────────────────────────────────

def ws_push(user_id, title, body, url='/dashboard/', tag='beitdesk',
            level='info', notif_id=None):
    """
    Push a notification to a user's WebSocket connection instantly.
    Non-blocking — uses async_to_sync to call from synchronous Django views.
    """
    try:
        from channels.layers import get_channel_layer
        from asgiref.sync import async_to_sync

        channel_layer = get_channel_layer()
        if not channel_layer:
            return False

        payload = {
            'type':  'notification',
            'id':    notif_id,
            'title': title,
            'body':  body,
            'url':   url,
            'tag':   tag,
            'icon':  '/static/pwa/icon-192.png',
            'level': level,
        }
        async_to_sync(channel_layer.group_send)(
            f'user_{user_id}', payload
        )
        return True
    except Exception as e:
        logger.debug('WS push failed for user %s: %s', user_id, e)
        return False


def ws_broadcast_staff(ticket_id, title, status, priority, url):
    """
    Broadcast a ticket update to all connected IT staff (live feed).
    """
    try:
        from channels.layers import get_channel_layer
        from asgiref.sync import async_to_sync

        channel_layer = get_channel_layer()
        if not channel_layer:
            return

        async_to_sync(channel_layer.group_send)(
            'it_staff', {
                'type':      'ticket_update',
                'ticket_id': ticket_id,
                'title':     title,
                'status':    status,
                'priority':  priority,
                'url':       url,
            }
        )
    except Exception as e:
        logger.debug('Staff broadcast failed: %s', e)


# ── VAPID Web Push (background / browser closed) ─────────────────────────────

def vapid_push(user, title, body, url='/dashboard/', tag='beitdesk'):
    """
    Send a real OS-level push notification using VAPID / pywebpush.
    Works even when the browser tab is closed.
    """
    try:
        profile = user.profile
        if not getattr(profile, 'push_enabled', False):
            return False
        if not getattr(profile, 'push_subscription', None):
            return False

        subscription = json.loads(profile.push_subscription)
        if not subscription.get('endpoint'):
            return False

        if not settings.VAPID_PUBLIC_KEY or not settings.VAPID_PRIVATE_KEY:
            return False

        from pywebpush import webpush
        import base64

        private_key_pem = base64.urlsafe_b64decode(
            settings.VAPID_PRIVATE_KEY + '==').decode()

        payload = json.dumps({
            'title': title, 'body': body,
            'url':   url,  'tag':  tag,
            'icon':  '/static/pwa/icon-192.png',
            'badge': '/static/pwa/icon-72.png',
        })

        webpush(
            subscription_info=subscription,
            data=payload,
            vapid_private_key=private_key_pem,
            vapid_claims={
                'sub': f'mailto:{settings.VAPID_EMAIL}',
                'aud': '/'.join(subscription['endpoint'].split('/')[:3]),
            },
        )
        return True
    except Exception as e:
        logger.debug('VAPID push failed for %s: %s', user.username, e)
        return False


# ── PendingNotification queue ─────────────────────────────────────────────────

def queue_notification(user, title, body, url, tag, level='info'):
    """
    Save notification to DB so it can be delivered when user reconnects.
    Returns the PendingNotification pk for ack tracking.
    """
    try:
        from helpdesk.models import PendingNotification
        n = PendingNotification.objects.create(
            user=user,
            payload=json.dumps({
                'title': title, 'body': body,
                'url': url, 'tag': tag,
                'icon': '/static/pwa/icon-192.png',
                'level': level,
            }),
            delivered=False,
        )
        return n.pk
    except Exception as e:
        logger.warning('Failed to queue notification: %s', e)
        return None


# ── Main notification functions ───────────────────────────────────────────────

def notify(user, title, body, url='/dashboard/', tag='beitdesk',
           level='info', email_subject=None):
    """
    Deliver a notification to a user via all available channels:
    1. WebSocket (instant if online)
    2. VAPID push (background)
    3. DB queue (flush on reconnect)
    4. Email (if email_subject provided and VAPID failed)
    """
    # Queue first so we have the ID
    notif_id = queue_notification(user, title, body, url, tag, level)

    # 1. WebSocket — instant if browser is open
    ws_ok = ws_push(user.pk, title, body, url, tag, level, notif_id)

    # 2. VAPID push — background even if browser closed
    vapid_ok = vapid_push(user, title, body, url, tag)

    # 3. Email fallback for important notifications
    if email_subject and not vapid_ok and user.email:
        try:
            from django.core.mail import send_mail
            send_mail(
                subject=f'[BeitDesk] {email_subject}',
                message=f'{body}\n\nView: http://localhost:8000{url}',
                from_email='noreply@beitbridge.gov.zw',
                recipient_list=[user.email],
                fail_silently=True,
            )
        except Exception:
            pass

    logger.debug('notify(%s): ws=%s vapid=%s id=%s', user.username, ws_ok, vapid_ok, notif_id)
    return notif_id


# ── Specific notification triggers ───────────────────────────────────────────

def notify_ticket_assigned(ticket):
    """Notify IT staff when a ticket is assigned to them."""
    if not ticket.assigned_to:
        return
    user = ticket.assigned_to
    try:
        if not user.profile.notify_assigned:
            return
    except Exception:
        pass

    url = f'/dashboard/tickets/{ticket.ticket_id}/'
    notify(
        user,
        title=f'Ticket Assigned — {ticket.ticket_id}',
        body=ticket.title,
        url=url,
        tag=f'assigned-{ticket.ticket_id}',
        level='info',
        email_subject=f'Ticket Assigned — {ticket.ticket_id}',
    )
    # Also broadcast to all IT staff live feed
    ws_broadcast_staff(
        ticket.ticket_id, ticket.title,
        ticket.status, ticket.priority, url)


def notify_ticket_status(ticket, old_status, changed_by):
    """Notify requester when their ticket status changes."""
    if not ticket.requester:
        return
    user = ticket.requester
    if user == changed_by:
        return
    try:
        if not user.profile.notify_status:
            return
    except Exception:
        pass

    STATUS_LABELS = {
        'OPEN':'Opened','IN_PROGRESS':'In Progress','PENDING':'Pending',
        'RESOLVED':'Resolved','CLOSED':'Closed','REOPENED':'Reopened',
    }
    new_label = STATUS_LABELS.get(ticket.status, ticket.status.replace('_',' ').title())
    level = 'success' if ticket.status == 'RESOLVED' else \
            'warning' if ticket.status == 'IN_PROGRESS' else 'info'

    url = f'/dashboard/portal/ticket/{ticket.ticket_id}/' \
          if not user.is_staff else f'/dashboard/tickets/{ticket.ticket_id}/'

    notify(
        user,
        title=f'Request {ticket.ticket_id} — {new_label}',
        body=ticket.title,
        url=url,
        tag=f'status-{ticket.ticket_id}',
        level=level,
    )


def notify_new_comment(ticket, comment):
    """Notify relevant users when a comment is added."""
    # Notify assignee if the commenter is not them
    if ticket.assigned_to and comment.author != ticket.assigned_to:
        url = f'/dashboard/tickets/{ticket.ticket_id}/'
        notify(
            ticket.assigned_to,
            title=f'New comment — {ticket.ticket_id}',
            body=f'{comment.author.get_full_name() or comment.author.username}: {comment.body[:80]}',
            url=url,
            tag=f'comment-{ticket.ticket_id}',
            level='info',
        )

    # Notify requester when IT staff replies (portal users)
    if (ticket.requester and comment.author.is_staff
            and not ticket.requester.is_staff
            and comment.author != ticket.requester):
        url = f'/dashboard/portal/ticket/{ticket.ticket_id}/'
        notify(
            ticket.requester,
            title=f'IT Team replied — {ticket.ticket_id}',
            body=comment.body[:100],
            url=url,
            tag=f'reply-{ticket.ticket_id}',
            level='info',
        )


def notify_sla_breach(ticket):
    """Notify assignee and broadcast to all IT staff on SLA breach."""
    url = f'/dashboard/tickets/{ticket.ticket_id}/'
    msg = f'SLA breached: {ticket.title}'

    # Notify assignee
    if ticket.assigned_to:
        notify(
            ticket.assigned_to,
            title=f'⚠ SLA Breach — {ticket.ticket_id}',
            body=msg,
            url=url,
            tag=f'sla-{ticket.ticket_id}',
            level='danger',
        )

    # Broadcast to all IT staff
    ws_broadcast_staff(ticket.ticket_id, f'⚠ SLA BREACH: {ticket.title}',
                       ticket.status, ticket.priority, url)
