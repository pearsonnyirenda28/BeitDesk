"""
BeitDesk Notification Service
Handles email + true Web Push (VAPID) notifications.
Falls back gracefully to in-app polling if VAPID keys not configured.
"""
import json
import logging
from django.conf import settings

logger = logging.getLogger(__name__)


def send_push(user, title, body, url='/dashboard/', tag='beitdesk'):
    """
    Send a true Web Push notification to a user's subscribed browser.
    Uses pywebpush with VAPID authentication.
    Falls back silently if not configured.
    """
    try:
        profile = user.profile
        if not profile.push_enabled or not profile.push_subscription:
            return False

        subscription = json.loads(profile.push_subscription)
        if not subscription.get('endpoint'):
            return False

        if not settings.VAPID_PUBLIC_KEY or not settings.VAPID_PRIVATE_KEY:
            logger.debug('VAPID keys not configured — skipping push for %s', user.username)
            return False

        from pywebpush import webpush, WebPushException
        import base64

        # Decode private key from base64 PEM
        private_key_pem = base64.urlsafe_b64decode(
            settings.VAPID_PRIVATE_KEY + '==').decode()

        payload = json.dumps({
            'title': title,
            'body':  body,
            'url':   url,
            'tag':   tag,
            'icon':  '/static/pwa/icon-192.png',
            'badge': '/static/pwa/icon-72.png',
        })

        webpush(
            subscription_info=subscription,
            data=payload,
            vapid_private_key=private_key_pem,
            vapid_claims={
                'sub': f'mailto:{settings.VAPID_EMAIL}',
                'aud': subscription['endpoint'].split('/')[2],
            },
        )
        return True

    except Exception as e:
        logger.warning('Push notification failed for %s: %s', user.username, e)
        return False


def notify_ticket_assigned(ticket):
    """Notify assignee when a ticket is assigned to them."""
    if not ticket.assigned_to:
        return
    user = ticket.assigned_to
    try:
        if not user.profile.notify_assigned:
            return
    except Exception:
        return

    title = f'Ticket Assigned — {ticket.ticket_id}'
    body  = f'{ticket.title}'
    url   = f'/dashboard/tickets/{ticket.ticket_id}/'

    # Try push first
    pushed = send_push(user, title, body, url, tag=f'ticket-{ticket.ticket_id}')

    # In-app notification always
    try:
        from helpdesk.models import PendingNotification
        import json as _json
        PendingNotification.objects.create(
            user=user,
            payload=_json.dumps({
                'title': title, 'body': body,
                'url': url, 'tag': f'ticket-{ticket.ticket_id}',
                'icon': '/static/pwa/icon-192.png',
            }))
    except Exception:
        pass

    # Email fallback
    if not pushed:
        try:
            from django.core.mail import send_mail
            send_mail(
                subject=f'[BeitDesk] {title}',
                message=f'You have been assigned ticket {ticket.ticket_id}:\n\n'
                        f'{ticket.title}\n\nView: http://localhost:8000{url}',
                from_email='noreply@beitbridge.gov.zw',
                recipient_list=[user.email] if user.email else [],
                fail_silently=True,
            )
        except Exception:
            pass


def notify_ticket_status(ticket, old_status, changed_by):
    """Notify requester when their ticket status changes."""
    if not ticket.requester:
        return
    user = ticket.requester
    if user == changed_by:
        return  # Don't notify about your own changes

    try:
        if not user.profile.notify_status:
            return
    except Exception:
        return

    status_labels = {
        'open': 'Opened', 'in_progress': 'In Progress',
        'resolved': 'Resolved', 'closed': 'Closed',
    }
    new_label = status_labels.get(ticket.status, ticket.status.replace('_',' ').title())
    title = f'Request {ticket.ticket_id} — {new_label}'
    body  = ticket.title
    url   = f'/dashboard/portal/ticket/{ticket.ticket_id}/' if not user.is_staff \
            else f'/dashboard/tickets/{ticket.ticket_id}/'

    send_push(user, title, body, url, tag=f'status-{ticket.ticket_id}')

    try:
        from helpdesk.models import PendingNotification
        import json as _json
        PendingNotification.objects.create(
            user=user,
            payload=_json.dumps({
                'title': title, 'body': body,
                'url': url, 'tag': f'status-{ticket.ticket_id}',
                'icon': '/static/pwa/icon-192.png',
            }))
    except Exception:
        pass


def notify_new_comment(ticket, comment):
    """Notify relevant users when a comment is added."""
    notified = set()

    # Notify assignee if commenter is not the assignee
    if ticket.assigned_to and comment.author != ticket.assigned_to:
        notified.add(ticket.assigned_to.pk)
        title = f'New comment on {ticket.ticket_id}'
        body  = f'{comment.author.get_full_name() or comment.author.username}: {comment.body[:80]}'
        url   = f'/dashboard/tickets/{ticket.ticket_id}/'
        send_push(ticket.assigned_to, title, body, url, tag=f'comment-{ticket.ticket_id}')

    # Notify requester if commenter is IT staff (update from IT team)
    if ticket.requester and ticket.requester.pk not in notified:
        if comment.author.is_staff and not ticket.requester.is_staff:
            title = f'IT Team replied to {ticket.ticket_id}'
            body  = comment.body[:80]
            url   = f'/dashboard/portal/ticket/{ticket.ticket_id}/'
            send_push(ticket.requester, title, body, url, tag=f'reply-{ticket.ticket_id}')
