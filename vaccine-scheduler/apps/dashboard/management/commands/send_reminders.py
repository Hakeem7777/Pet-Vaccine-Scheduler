"""
Management command to send vaccination reminder emails.
Run via cron every hour: python manage.py send_reminders
Only sends to users whose preferred_hour matches the current hour in their timezone.
"""
import datetime
import logging
import os
from zoneinfo import ZoneInfo

from django.core.management.base import BaseCommand
from django.utils import timezone

from apps.dashboard.models import ReminderPreference, ReminderLog
from apps.patients.views import get_visible_dogs_queryset
from apps.subscriptions.permissions import has_pro_access
from apps.vaccinations.services import scheduler_service

logger = logging.getLogger(__name__)


def get_noncore_for_dog(dog):
    """
    Derive noncore vaccine selections from the dog's environment flags.
    Mirrors the frontend logic in ScheduleView.jsx.
    """
    selected = []
    if dog.env_daycare_boarding or dog.env_dog_parks or dog.env_travel_shows:
        selected.append('noncore_bord_in')
        selected.append('noncore_flu')
    if dog.env_tick_exposure:
        selected.append('noncore_lyme')
    return selected


class Command(BaseCommand):
    help = 'Send vaccination reminder emails to users who have reminders enabled'

    def add_arguments(self, parser):
        parser.add_argument(
            '--dry-run',
            action='store_true',
            help='Print what would be sent without actually sending emails',
        )
        parser.add_argument(
            '--force',
            action='store_true',
            help='Send emails immediately, skipping the preferred-hour and '
                 'dedup checks. Does not log to ReminderLog, so the '
                 'scheduled send at the user\'s preferred hour still fires.',
        )

    def handle(self, *args, **options):
        dry_run = options['dry_run']
        force = options['force']
        now = timezone.now()
        today = now.date()

        prefs = (
            ReminderPreference.objects
            .filter(reminders_enabled=True, user__email_verified=True)
            .select_related('user')
        )

        if not prefs.exists():
            self.stdout.write("No users have reminders enabled.")
            return

        if not os.environ.get('RESEND_API_KEY') and not dry_run:
            self.stderr.write(
                self.style.ERROR("RESEND_API_KEY not set. Cannot send emails.")
            )
            return

        email_service = None
        if not dry_run:
            from apps.email_service.services import EmailService
            try:
                email_service = EmailService()
            except ValueError as e:
                self.stderr.write(self.style.ERROR(str(e)))
                return

        total_sent = 0
        total_skipped = 0
        total_errors = 0
        total_digest_items = 0

        for pref in prefs:
            user = pref.user
            if not has_pro_access(user):
                continue

            # Check if the current hour in the user's timezone matches their preferred hour
            try:
                user_tz = ZoneInfo(pref.preferred_timezone)
            except (KeyError, Exception):
                user_tz = ZoneInfo('UTC')
            user_local_hour = now.astimezone(user_tz).hour
            if not force and user_local_hour != pref.preferred_hour:
                continue

            dogs = get_visible_dogs_queryset(user)

            if not dogs.exists():
                continue

            lead_time_days = pref.lead_time_days
            interval_hours = pref.interval_hours
            user_name = user.first_name or user.username or user.email

            # Phase A: Collect all candidates across all dogs for this user
            overdue_items = []
            due_today_items = []
            upcoming_items = []

            for dog in dogs:
                selected_noncore = get_noncore_for_dog(dog)

                try:
                    schedule = scheduler_service.calculate_schedule_for_dog(
                        dog=dog,
                        selected_noncore=selected_noncore,
                        reference_date=today,
                    )
                except Exception as e:
                    logger.error(
                        f"Error calculating schedule for dog {dog.id} ({dog.name}): {e}"
                    )
                    continue

                # Collect candidates: overdue + items within lead_time window
                candidates = []

                for item in schedule.get('overdue', []):
                    candidates.append(item)

                for item in schedule.get('upcoming', []):
                    if item.get('days_until', 999) <= lead_time_days:
                        candidates.append(item)

                for item in schedule.get('future', []):
                    if item.get('days_until', 999) <= lead_time_days:
                        candidates.append(item)

                for item in candidates:
                    vaccine_id = item.get('vaccine_id', '')
                    vaccine_name = item.get('vaccine', 'Unknown Vaccine')
                    dose_info = item.get('dose', 'N/A')
                    dose_number = item.get('dose_number')
                    due_date_str = item.get('date', '')
                    days_overdue = item.get('days_overdue')
                    days_until = item.get('days_until')

                    if days_overdue is not None:
                        days_remaining = -days_overdue
                    elif days_until is not None:
                        days_remaining = days_until
                    else:
                        continue

                    try:
                        due_date = datetime.datetime.strptime(due_date_str, "%Y-%m-%d").date()
                    except (ValueError, TypeError):
                        continue

                    # Check if a reminder was sent recently enough
                    # --force skips dedup so the scheduled send still fires
                    if not force:
                        last_log = (
                            ReminderLog.objects
                            .filter(
                                user=user,
                                dog=dog,
                                vaccine_id=vaccine_id,
                                dose_number=dose_number,
                                scheduled_date=due_date,
                            )
                            .order_by('-sent_at')
                            .first()
                        )

                        if last_log:
                            time_since_last = now - last_log.sent_at
                            if time_since_last < datetime.timedelta(hours=interval_hours):
                                total_skipped += 1
                                continue

                    formatted_due_date = due_date.strftime("%B %d, %Y")
                    entry = {
                        'dog': dog,
                        'dog_name': dog.name,
                        'vaccine_id': vaccine_id,
                        'vaccine_name': vaccine_name,
                        'dose_info': dose_info,
                        'dose_number': dose_number,
                        'due_date': due_date,
                        'due_date_formatted': formatted_due_date,
                        'days_remaining': days_remaining,
                    }

                    if days_remaining < 0:
                        entry['days_overdue'] = abs(days_remaining)
                        overdue_items.append(entry)
                    elif days_remaining == 0:
                        due_today_items.append(entry)
                    else:
                        upcoming_items.append(entry)

            # Phase B: Send emails for this user

            # B1: Send a single digest for all overdue items
            if overdue_items:
                digest_data = [
                    {
                        'dog_name': item['dog_name'],
                        'vaccine_name': item['vaccine_name'],
                        'dose_info': item['dose_info'],
                        'due_date': item['due_date_formatted'],
                        'days_overdue': item['days_overdue'],
                    }
                    for item in overdue_items
                ]

                if dry_run:
                    dog_count = len({item['dog_name'] for item in overdue_items})
                    self.stdout.write(
                        f"  [DRY RUN] Would send overdue digest to {user.email}: "
                        f"{len(overdue_items)} vaccine(s) across {dog_count} dog(s)"
                    )
                    for item in overdue_items:
                        self.stdout.write(
                            f"    - {item['dog_name']}: {item['vaccine_name']} "
                            f"({item['dose_info']}) due {item['due_date_formatted']} "
                            f"({item['days_overdue']} days overdue)"
                        )
                    total_sent += 1
                    total_digest_items += len(overdue_items)
                else:
                    result = email_service.send_overdue_digest_email(
                        to_email=user.email,
                        user_name=user_name,
                        overdue_items=digest_data,
                    )

                    if result['success']:
                        # Don't log when --force so the scheduled send still fires
                        if not force:
                            ReminderLog.objects.bulk_create([
                                ReminderLog(
                                    user=user,
                                    dog=item['dog'],
                                    vaccine_id=item['vaccine_id'],
                                    dose_number=item['dose_number'],
                                    scheduled_date=item['due_date'],
                                    sent_at=now,
                                )
                                for item in overdue_items
                            ])
                        total_sent += 1
                        total_digest_items += len(overdue_items)
                        logger.info(
                            f"Sent overdue digest to {user.email} with "
                            f"{len(overdue_items)} vaccine(s)"
                        )
                    else:
                        total_errors += 1
                        logger.error(
                            f"Failed to send overdue digest to {user.email}: "
                            f"{result['message']}"
                        )

            # B2: Send a single digest for all due-today items
            if due_today_items:
                digest_data = [
                    {
                        'dog_name': item['dog_name'],
                        'vaccine_name': item['vaccine_name'],
                        'dose_info': item['dose_info'],
                        'due_date': item['due_date_formatted'],
                    }
                    for item in due_today_items
                ]

                if dry_run:
                    dog_count = len({item['dog_name'] for item in due_today_items})
                    self.stdout.write(
                        f"  [DRY RUN] Would send due-today digest to {user.email}: "
                        f"{len(due_today_items)} vaccine(s) across {dog_count} dog(s)"
                    )
                    for item in due_today_items:
                        self.stdout.write(
                            f"    - {item['dog_name']}: {item['vaccine_name']} "
                            f"({item['dose_info']}) due today"
                        )
                    total_sent += 1
                    total_digest_items += len(due_today_items)
                else:
                    result = email_service.send_due_today_digest_email(
                        to_email=user.email,
                        user_name=user_name,
                        due_today_items=digest_data,
                    )

                    if result['success']:
                        if not force:
                            ReminderLog.objects.bulk_create([
                                ReminderLog(
                                    user=user,
                                    dog=item['dog'],
                                    vaccine_id=item['vaccine_id'],
                                    dose_number=item['dose_number'],
                                    scheduled_date=item['due_date'],
                                    sent_at=now,
                                )
                                for item in due_today_items
                            ])
                        total_sent += 1
                        total_digest_items += len(due_today_items)
                        logger.info(
                            f"Sent due-today digest to {user.email} with "
                            f"{len(due_today_items)} vaccine(s)"
                        )
                    else:
                        total_errors += 1
                        logger.error(
                            f"Failed to send due-today digest to {user.email}: "
                            f"{result['message']}"
                        )

            # B3: Send individual emails for upcoming items
            for item in upcoming_items:
                if dry_run:
                    self.stdout.write(
                        f"  [DRY RUN] Would send to {user.email}: "
                        f"{item['dog_name']} - {item['vaccine_name']} "
                        f"({item['dose_info']}) due {item['due_date_formatted']} "
                        f"({item['days_remaining']} days)"
                    )
                    total_sent += 1
                    continue

                result = email_service.send_reminder_email(
                    to_email=user.email,
                    user_name=user_name,
                    dog_name=item['dog_name'],
                    vaccine_name=item['vaccine_name'],
                    dose_info=item['dose_info'],
                    due_date=item['due_date_formatted'],
                    days_remaining=item['days_remaining'],
                )

                if result['success']:
                    if not force:
                        ReminderLog.objects.create(
                            user=user,
                            dog=item['dog'],
                            vaccine_id=item['vaccine_id'],
                            dose_number=item['dose_number'],
                            scheduled_date=item['due_date'],
                            sent_at=now,
                        )
                    total_sent += 1
                    logger.info(
                        f"Sent reminder to {user.email} for "
                        f"{item['dog_name']} - {item['vaccine_name']}"
                    )
                else:
                    total_errors += 1
                    logger.error(
                        f"Failed to send reminder to {user.email}: "
                        f"{result['message']}"
                    )

        prefix = "[DRY RUN] " if dry_run else ""
        self.stdout.write(
            self.style.SUCCESS(
                f"\n{prefix}Reminders complete: "
                f"{total_sent} sent ({total_digest_items} in digests), "
                f"{total_skipped} skipped (too recent), "
                f"{total_errors} errors"
            )
        )
