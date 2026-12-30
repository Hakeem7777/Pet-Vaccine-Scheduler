"""
Email service for sending vaccination schedules via Resend.
"""
import os
import base64
from datetime import datetime
from typing import List, Optional

import resend

from .pdf_generator import generate_schedule_pdf
from .ics_generator import generate_ics_content, generate_google_calendar_url


# Important notice text (matches FAQ page)
IMPORTANT_NOTICE = """Vaccine schedules are generated based on AAHA (American Animal Hospital Association) and WSAVA (World Small Animal Veterinary Association) guidelines. This information is provided for educational purposes only and does not constitute veterinary advice. Always consult with a licensed veterinarian for decisions about your dog's health and vaccination schedule."""


class EmailService:
    """Service for sending vaccination schedule emails via Resend."""

    def __init__(self):
        self.api_key = os.environ.get('RESEND_API_KEY')
        self.from_email = os.environ.get('RESEND_FROM_EMAIL', 'onboarding@resend.dev')

        if not self.api_key:
            raise ValueError("RESEND_API_KEY environment variable is not set")

        resend.api_key = self.api_key

    def _send(self, payload):
        # Never redirect messages (which could disclose OTPs). Reject non-test recipients.
        if os.environ.get('DJANGO_SETTINGS_MODULE') == 'config.settings.staging':
            allowed = {v.strip().lower() for v in os.environ.get('PVC_STAGING_EMAIL_ALLOWLIST', '').split(',') if v.strip()}
            recipients = []
            for field in ('to', 'cc', 'bcc'):
                values = payload.get(field) or []
                recipients.extend([values] if isinstance(values, str) else values)
            if not recipients or any(not isinstance(v, str) or v.strip().lower() not in allowed for v in recipients):
                raise ValueError('Staging email recipient is not allowlisted')
        return resend.Emails.send(payload)

    def _get_admin_email(self):
        """Get the admin notification email from environment."""
        return os.environ.get('CONTACT_ADMIN_EMAIL')

    def _get_support_email(self):
        """Get the support email from environment."""
        return os.environ.get('SUPPORT_EMAIL', 'support@petvaxcalendar.com')

    def send_schedule_email(
        self,
        to_emails: List[str],
        dog_name: str,
        dog_info: dict,
        schedule: dict,
        history_analysis: Optional[str] = None
    ) -> dict:
        """
        Send vaccination schedule email with PDF and ICS attachments.

        Args:
            to_emails: List of recipient email addresses
            dog_name: Name of the dog
            dog_info: Dog information dict (breed, age, birth_date, etc.)
            schedule: Schedule dict with overdue, upcoming, future arrays
            history_analysis: Optional AI analysis of vaccination history

        Returns:
            dict with success status and message
        """
        # Generate HTML content
        html_content = self._generate_email_html(
            dog_name, dog_info, schedule, history_analysis
        )

        # Generate plain text content
        plain_content = self._generate_email_text(
            dog_name, dog_info, schedule, history_analysis
        )

        # Generate PDF
        pdf_content = generate_schedule_pdf(dog_name, dog_info, schedule, history_analysis)

        # Generate ICS file
        ics_content = generate_ics_content(dog_name, schedule)

        # Prepare attachments
        attachments = [
            {
                "filename": f"{dog_name.replace(' ', '_')}_vaccination_schedule.pdf",
                "content": base64.b64encode(pdf_content).decode(),
                "content_type": "application/pdf"
            },
            {
                "filename": f"{dog_name.replace(' ', '_')}_vaccine_schedule.ics",
                "content": base64.b64encode(ics_content.encode()).decode(),
                "content_type": "text/calendar"
            }
        ]

        # Send email
        try:
            response = self._send({
                "from": self.from_email,
                "to": to_emails,
                "subject": f"Vaccination Schedule for {dog_name}",
                "html": html_content,
                "text": plain_content,
                "attachments": attachments
            })

            return {
                'success': True,
                'message': f"Email sent successfully to {len(to_emails)} recipient(s)",
                'id': response.get('id')
            }
        except Exception as e:
            return {
                'success': False,
                'message': str(e),
                'status_code': 500
            }

    def send_reminder_email(
        self,
        to_email: str,
        user_name: str,
        dog_name: str,
        vaccine_name: str,
        dose_info: str,
        due_date: str,
        days_remaining: int,
    ) -> dict:
        """
        Send a simple vaccination reminder email.

        Args:
            to_email: Recipient email
            user_name: User's display name
            dog_name: Dog's name
            vaccine_name: Vaccine display name
            dose_info: Dose description (e.g. "Initial Series: Dose 2")
            due_date: Formatted due date string (e.g. "January 15, 2026")
            days_remaining: Days until due (negative = overdue)

        Returns:
            dict with success status and message
        """
        if days_remaining < 0:
            urgency_text = f"<strong>{abs(days_remaining)} day(s) overdue</strong>"
            urgency_color = "#E53E3E"
            subject_prefix = "OVERDUE"
        elif days_remaining == 0:
            urgency_text = "<strong>Due today</strong>"
            urgency_color = "#E53E3E"
            subject_prefix = "TODAY"
        elif days_remaining <= 3:
            urgency_text = f"Due in <strong>{days_remaining} day(s)</strong>"
            urgency_color = "#FF9C3B"
            subject_prefix = "SOON"
        else:
            urgency_text = f"Due in <strong>{days_remaining} day(s)</strong>"
            urgency_color = "#006D9C"
            subject_prefix = "REMINDER"

        html_content = f"""
<!DOCTYPE html>
<html>
<head>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>Vaccination Reminder for {dog_name}</title>
</head>
<body style="margin: 0; padding: 0; font-family: 'Segoe UI', Arial, sans-serif; background-color: #f7fafc; color: #333f48;">
    <table cellpadding="0" cellspacing="0" width="100%" style="max-width: 600px; margin: 0 auto; background-color: #ffffff;">
        <tr>
            <td style="background-color: #006D9C; padding: 30px 40px; text-align: center;">
                <h1 style="margin: 0; color: #ffffff; font-size: 24px; font-weight: 700;">
                    Vaccination Reminder
                </h1>
                <p style="margin: 10px 0 0; color: rgba(255,255,255,0.9); font-size: 16px;">
                    {dog_name}
                </p>
            </td>
        </tr>
        <tr>
            <td style="padding: 30px 40px;">
                <p style="margin: 0 0 20px; font-size: 16px; line-height: 1.6;">
                    Hi {user_name},
                </p>
                <p style="margin: 0 0 20px; font-size: 16px; line-height: 1.6;">
                    This is a reminder about an upcoming vaccination for <strong>{dog_name}</strong>.
                </p>
                <table cellpadding="0" cellspacing="0" width="100%" style="background-color: #f7fafc; border-radius: 8px; border-left: 4px solid {urgency_color};">
                    <tr>
                        <td style="padding: 20px;">
                            <table cellpadding="0" cellspacing="0" width="100%">
                                <tr>
                                    <td style="padding: 5px 0; color: #5f6b76; width: 40%;">Vaccine:</td>
                                    <td style="padding: 5px 0; font-weight: 600;">{vaccine_name}</td>
                                </tr>
                                <tr>
                                    <td style="padding: 5px 0; color: #5f6b76;">Dose:</td>
                                    <td style="padding: 5px 0; font-weight: 600;">{dose_info}</td>
                                </tr>
                                <tr>
                                    <td style="padding: 5px 0; color: #5f6b76;">Due Date:</td>
                                    <td style="padding: 5px 0; font-weight: 600;">{due_date}</td>
                                </tr>
                                <tr>
                                    <td style="padding: 5px 0; color: #5f6b76;">Status:</td>
                                    <td style="padding: 5px 0; color: {urgency_color};">{urgency_text}</td>
                                </tr>
                            </table>
                        </td>
                    </tr>
                </table>
                <p style="margin: 20px 0 0; font-size: 14px; color: #718096; line-height: 1.6;">
                    Please schedule an appointment with your veterinarian.
                    You can manage your reminder settings in your dashboard.
                </p>
            </td>
        </tr>
        <tr>
            <td style="background-color: #333f48; padding: 25px 40px; text-align: center;">
                <p style="margin: 0; color: rgba(255,255,255); font-size: 12px;">
                    PetVaxCalendar - Dog Vaccination Scheduler<br>
                    You are receiving this because you enabled vaccination reminders.<br><br>
                    Questions or need help?<br>
                    <a href="mailto:{self._get_support_email()}" style="color: rgba(255,255,255);">{self._get_support_email()}</a>
                </p>
            </td>
        </tr>
    </table>
</body>
</html>
"""

        plain_content = f"""Vaccination Reminder for {dog_name}

Hi {user_name},

This is a reminder about an upcoming vaccination for {dog_name}.

Vaccine: {vaccine_name}
Dose: {dose_info}
Due Date: {due_date}
Status: {'Overdue by ' + str(abs(days_remaining)) + ' day(s)' if days_remaining < 0 else 'Due in ' + str(days_remaining) + ' day(s)'}

Please schedule an appointment with your veterinarian.
You can manage your reminder settings in your dashboard.

---
PetVaxCalendar - Dog Vaccination Scheduler
You are receiving this because you enabled vaccination reminders.
"""

        try:
            response = self._send({
                "from": self.from_email,
                "to": [to_email],
                "subject": f"[{subject_prefix}] {vaccine_name} for {dog_name} - {due_date}",
                "html": html_content,
                "text": plain_content,
            })
            return {
                'success': True,
                'message': "Reminder email sent successfully",
                'id': response.get('id'),
            }
        except Exception as e:
            return {
                'success': False,
                'message': str(e),
            }

    def send_overdue_digest_email(
        self,
        to_email: str,
        user_name: str,
        overdue_items: list,
    ) -> dict:
        """
        Send a single digest email listing all overdue vaccines across all dogs.

        Args:
            to_email: Recipient email
            user_name: User's display name
            overdue_items: List of dicts, each with:
                dog_name, vaccine_name, dose_info, due_date (formatted str), days_overdue (int)

        Returns:
            dict with success status and message
        """
        count = len(overdue_items)
        plural = "vaccine" if count == 1 else "vaccines"
        subject = f"[OVERDUE] {count} {plural} need attention"

        # Group items by dog name
        dogs = {}
        for item in overdue_items:
            dog_name = item['dog_name']
            if dog_name not in dogs:
                dogs[dog_name] = []
            dogs[dog_name].append(item)

        # Build HTML vaccine rows grouped by dog
        dog_sections_html = ""
        dog_sections_text = ""

        for dog_name, items in dogs.items():
            dog_sections_html += f"""
                <tr>
                    <td style="padding: 20px 0 8px;">
                        <h3 style="margin: 0; color: #333f48; font-size: 16px; font-weight: 700;">
                            {dog_name}
                        </h3>
                    </td>
                </tr>"""

            dog_sections_text += f"\n{dog_name}\n" + "-" * len(dog_name) + "\n"

            for item in items:
                days = item['days_overdue']
                dog_sections_html += f"""
                <tr>
                    <td style="padding: 4px 0;">
                        <table cellpadding="0" cellspacing="0" width="100%" style="background-color: #f7fafc; border-radius: 8px; border-left: 4px solid #E53E3E;">
                            <tr>
                                <td style="padding: 14px 18px;">
                                    <table cellpadding="0" cellspacing="0" width="100%">
                                        <tr>
                                            <td style="padding: 3px 0; color: #5f6b76; width: 35%; font-size: 14px;">Vaccine:</td>
                                            <td style="padding: 3px 0; font-weight: 600; font-size: 14px;">{item['vaccine_name']}</td>
                                        </tr>
                                        <tr>
                                            <td style="padding: 3px 0; color: #5f6b76; font-size: 14px;">Dose:</td>
                                            <td style="padding: 3px 0; font-weight: 600; font-size: 14px;">{item['dose_info']}</td>
                                        </tr>
                                        <tr>
                                            <td style="padding: 3px 0; color: #5f6b76; font-size: 14px;">Due Date:</td>
                                            <td style="padding: 3px 0; font-weight: 600; font-size: 14px;">{item['due_date']}</td>
                                        </tr>
                                        <tr>
                                            <td style="padding: 3px 0; color: #5f6b76; font-size: 14px;">Status:</td>
                                            <td style="padding: 3px 0; color: #E53E3E; font-weight: 600; font-size: 14px;">{days} day(s) overdue</td>
                                        </tr>
                                    </table>
                                </td>
                            </tr>
                        </table>
                    </td>
                </tr>"""

                dog_sections_text += (
                    f"  - {item['vaccine_name']} ({item['dose_info']})\n"
                    f"    Due: {item['due_date']} — {days} day(s) overdue\n"
                )

        html_content = f"""
<!DOCTYPE html>
<html>
<head>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>Overdue Vaccination Digest</title>
</head>
<body style="margin: 0; padding: 0; font-family: 'Segoe UI', Arial, sans-serif; background-color: #f7fafc; color: #333f48;">
    <table cellpadding="0" cellspacing="0" width="100%" style="max-width: 600px; margin: 0 auto; background-color: #ffffff;">
        <tr>
            <td style="background-color: #006D9C; padding: 30px 40px; text-align: center;">
                <h1 style="margin: 0; color: #ffffff; font-size: 24px; font-weight: 700;">
                    Overdue Vaccinations
                </h1>
                <p style="margin: 10px 0 0; color: rgba(255,255,255,0.9); font-size: 16px;">
                    {count} {plural} need attention
                </p>
            </td>
        </tr>
        <tr>
            <td style="padding: 30px 40px;">
                <p style="margin: 0 0 20px; font-size: 16px; line-height: 1.6;">
                    Hi {user_name},
                </p>
                <p style="margin: 0 0 20px; font-size: 16px; line-height: 1.6;">
                    The following vaccinations are past due. Please schedule an appointment with your veterinarian.
                </p>
                <table cellpadding="0" cellspacing="0" width="100%">
                    {dog_sections_html}
                </table>
                <p style="margin: 20px 0 0; font-size: 14px; color: #718096; line-height: 1.6;">
                    You can manage your reminder settings in your dashboard.
                </p>
            </td>
        </tr>
        <tr>
            <td style="background-color: #333f48; padding: 25px 40px; text-align: center;">
                <p style="margin: 0; color: rgba(255,255,255); font-size: 12px;">
                    PetVaxCalendar - Dog Vaccination Scheduler<br>
                    You are receiving this because you enabled vaccination reminders.<br><br>
                    Questions or need help?<br>
                    <a href="mailto:{self._get_support_email()}" style="color: rgba(255,255,255);">{self._get_support_email()}</a>
                </p>
            </td>
        </tr>
    </table>
</body>
</html>
"""

        plain_content = f"""Overdue Vaccination Digest

Hi {user_name},

The following {count} {plural} are past due. Please schedule an appointment with your veterinarian.
{dog_sections_text}
You can manage your reminder settings in your dashboard.

---
PetVaxCalendar - Dog Vaccination Scheduler
You are receiving this because you enabled vaccination reminders.
"""

        try:
            response = self._send({
                "from": self.from_email,
                "to": [to_email],
                "subject": subject,
                "html": html_content,
                "text": plain_content,
            })
            return {
                'success': True,
                'message': "Overdue digest email sent successfully",
                'id': response.get('id'),
            }
        except Exception as e:
            return {
                'success': False,
                'message': str(e),
            }

    def send_due_today_digest_email(
        self,
        to_email: str,
        user_name: str,
        due_today_items: list,
    ) -> dict:
        """
        Send a single digest email listing all vaccines due today across all dogs.

        Args:
            to_email: Recipient email
            user_name: User's display name
            due_today_items: List of dicts, each with:
                dog_name, vaccine_name, dose_info, due_date (formatted str)

        Returns:
            dict with success status and message
        """
        count = len(due_today_items)
        plural = "vaccine" if count == 1 else "vaccines"
        subject = f"[TODAY] {count} {plural} due today"

        # Group items by dog name
        dogs = {}
        for item in due_today_items:
            dog_name = item['dog_name']
            if dog_name not in dogs:
                dogs[dog_name] = []
            dogs[dog_name].append(item)

        # Build HTML vaccine rows grouped by dog
        dog_sections_html = ""
        dog_sections_text = ""

        for dog_name, items in dogs.items():
            dog_sections_html += f"""
                <tr>
                    <td style="padding: 20px 0 8px;">
                        <h3 style="margin: 0; color: #333f48; font-size: 16px; font-weight: 700;">
                            {dog_name}
                        </h3>
                    </td>
                </tr>"""

            dog_sections_text += f"\n{dog_name}\n" + "-" * len(dog_name) + "\n"

            for item in items:
                dog_sections_html += f"""
                <tr>
                    <td style="padding: 4px 0;">
                        <table cellpadding="0" cellspacing="0" width="100%" style="background-color: #f7fafc; border-radius: 8px; border-left: 4px solid #E53E3E;">
                            <tr>
                                <td style="padding: 14px 18px;">
                                    <table cellpadding="0" cellspacing="0" width="100%">
                                        <tr>
                                            <td style="padding: 3px 0; color: #5f6b76; width: 35%; font-size: 14px;">Vaccine:</td>
                                            <td style="padding: 3px 0; font-weight: 600; font-size: 14px;">{item['vaccine_name']}</td>
                                        </tr>
                                        <tr>
                                            <td style="padding: 3px 0; color: #5f6b76; font-size: 14px;">Dose:</td>
                                            <td style="padding: 3px 0; font-weight: 600; font-size: 14px;">{item['dose_info']}</td>
                                        </tr>
                                        <tr>
                                            <td style="padding: 3px 0; color: #5f6b76; font-size: 14px;">Due Date:</td>
                                            <td style="padding: 3px 0; font-weight: 600; font-size: 14px;">{item['due_date']}</td>
                                        </tr>
                                        <tr>
                                            <td style="padding: 3px 0; color: #5f6b76; font-size: 14px;">Status:</td>
                                            <td style="padding: 3px 0; color: #E53E3E; font-weight: 600; font-size: 14px;">Due today</td>
                                        </tr>
                                    </table>
                                </td>
                            </tr>
                        </table>
                    </td>
                </tr>"""

                dog_sections_text += (
                    f"  - {item['vaccine_name']} ({item['dose_info']})\n"
                    f"    Due today ({item['due_date']})\n"
                )

        html_content = f"""
<!DOCTYPE html>
<html>
<head>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>Vaccinations Due Today</title>
</head>
<body style="margin: 0; padding: 0; font-family: 'Segoe UI', Arial, sans-serif; background-color: #f7fafc; color: #333f48;">
    <table cellpadding="0" cellspacing="0" width="100%" style="max-width: 600px; margin: 0 auto; background-color: #ffffff;">
        <tr>
            <td style="background-color: #006D9C; padding: 30px 40px; text-align: center;">
                <h1 style="margin: 0; color: #ffffff; font-size: 24px; font-weight: 700;">
                    Vaccinations Due Today
                </h1>
                <p style="margin: 10px 0 0; color: rgba(255,255,255,0.9); font-size: 16px;">
                    {count} {plural} due today
                </p>
            </td>
        </tr>
        <tr>
            <td style="padding: 30px 40px;">
                <p style="margin: 0 0 20px; font-size: 16px; line-height: 1.6;">
                    Hi {user_name},
                </p>
                <p style="margin: 0 0 20px; font-size: 16px; line-height: 1.6;">
                    The following vaccinations are due today. Please schedule an appointment with your veterinarian.
                </p>
                <table cellpadding="0" cellspacing="0" width="100%">
                    {dog_sections_html}
                </table>
                <p style="margin: 20px 0 0; font-size: 14px; color: #718096; line-height: 1.6;">
                    You can manage your reminder settings in your dashboard.
                </p>
            </td>
        </tr>
        <tr>
            <td style="background-color: #333f48; padding: 25px 40px; text-align: center;">
                <p style="margin: 0; color: rgba(255,255,255); font-size: 12px;">
                    PetVaxCalendar - Dog Vaccination Scheduler<br>
                    You are receiving this because you enabled vaccination reminders.<br><br>
                    Questions or need help?<br>
                    <a href="mailto:{self._get_support_email()}" style="color: rgba(255,255,255);">{self._get_support_email()}</a>
                </p>
            </td>
        </tr>
    </table>
</body>
</html>
"""

        plain_content = f"""Vaccinations Due Today

Hi {user_name},

The following {count} {plural} are due today. Please schedule an appointment with your veterinarian.
{dog_sections_text}
You can manage your reminder settings in your dashboard.

---
PetVaxCalendar - Dog Vaccination Scheduler
You are receiving this because you enabled vaccination reminders.
"""

        try:
            response = self._send({
                "from": self.from_email,
                "to": [to_email],
                "subject": subject,
                "html": html_content,
                "text": plain_content,
            })
            return {
                'success': True,
                'message': "Due today digest email sent successfully",
                'id': response.get('id'),
            }
        except Exception as e:
            return {
                'success': False,
                'message': str(e),
            }

    def _generate_email_html(
        self,
        dog_name: str,
        dog_info: dict,
        schedule: dict,
        history_analysis: Optional[str]
    ) -> str:
        """Generate HTML email content."""

        # Get Google Calendar URL for the first priority vaccine
        google_cal_url = generate_google_calendar_url(dog_name, schedule)

        html = f"""
<!DOCTYPE html>
<html>
<head>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>Vaccination Schedule for {dog_name}</title>
</head>
<body style="margin: 0; padding: 0; font-family: 'Segoe UI', Arial, sans-serif; background-color: #f7fafc; color: #333f48;">
    <table cellpadding="0" cellspacing="0" width="100%" style="max-width: 600px; margin: 0 auto; background-color: #ffffff;">
        <!-- Header -->
        <tr>
            <td style="background-color: #006D9C; padding: 30px 40px; text-align: center;">
                <h1 style="margin: 0; color: #ffffff; font-size: 24px; font-weight: 700;">
                    Vaccination Schedule
                </h1>
                <p style="margin: 10px 0 0; color: rgba(255,255,255,0.9); font-size: 16px;">
                    {dog_name}
                </p>
            </td>
        </tr>

        <!-- Dog Info -->
        <tr>
            <td style="padding: 30px 40px;">
                <table cellpadding="0" cellspacing="0" width="100%" style="background-color: #f7fafc; border-radius: 8px; padding: 20px;">
                    <tr>
                        <td style="padding: 15px;">
                            <h2 style="margin: 0 0 15px; color: #006D9C; font-size: 18px;">Dog Information</h2>
                            <table cellpadding="0" cellspacing="0" width="100%">
                                <tr>
                                    <td style="padding: 5px 0; color: #5f6b76; width: 40%;">Name:</td>
                                    <td style="padding: 5px 0; font-weight: 600;">{dog_name}</td>
                                </tr>
                                {f'<tr><td style="padding: 5px 0; color: #5f6b76;">Breed:</td><td style="padding: 5px 0; font-weight: 600;">{dog_info.get("breed", "N/A")}</td></tr>' if dog_info.get("breed") else ''}
                                <tr>
                                    <td style="padding: 5px 0; color: #5f6b76;">Age:</td>
                                    <td style="padding: 5px 0; font-weight: 600;">{dog_info.get("age_weeks", "N/A")} weeks ({dog_info.get("age_classification", "").title()})</td>
                                </tr>
                                <tr>
                                    <td style="padding: 5px 0; color: #5f6b76;">Birth Date:</td>
                                    <td style="padding: 5px 0; font-weight: 600;">{dog_info.get("birth_date", "N/A")}</td>
                                </tr>
                            </table>
                        </td>
                    </tr>
                </table>
            </td>
        </tr>

        <!-- Schedule Sections -->
        <tr>
            <td style="padding: 0 40px 30px;">
                {self._generate_schedule_section_html("Overdue Vaccines", schedule.get("overdue", []), "#E53E3E", "#FFF5F5")}
                {self._generate_schedule_section_html("Upcoming (Next 30 Days)", schedule.get("upcoming", []), "#FF9C3B", "#FFFAF0")}
                {self._generate_schedule_section_html("Future Vaccines", schedule.get("future", []), "#2AB57F", "#F0FFF4")}
            </td>
        </tr>

        <!-- History Analysis -->
        {self._generate_history_analysis_html(history_analysis) if history_analysis else ''}

        <!-- Important Notice -->
        <tr>
            <td style="padding: 0 40px 30px;">
                <table cellpadding="0" cellspacing="0" width="100%" style="background-color: #FFF8E6; border-radius: 8px; border: 1px solid #F0E6D2;">
                    <tr>
                        <td style="padding: 20px;">
                            <h3 style="margin: 0 0 10px; color: #8B6914; font-size: 14px; font-weight: 700;">Important Notice</h3>
                            <p style="margin: 0; color: #5f6b76; font-size: 13px; line-height: 1.6;">
                                {IMPORTANT_NOTICE}
                            </p>
                        </td>
                    </tr>
                </table>
            </td>
        </tr>

        <!-- Footer -->
        <tr>
            <td style="background-color: #333f48; padding: 25px 40px; text-align: center;">
                <p style="margin: 0; color: rgba(255,255,255,0.7); font-size: 12px;">
                    This email was sent from Vaccine Scheduler.<br>
                    Generated on {datetime.now().strftime("%B %d, %Y at %I:%M %p")}<br><br>
                    Questions or need help?<br>
                    <a href="mailto:{self._get_support_email()}" style="color: rgba(255,255,255,0.9);">{self._get_support_email()}</a>
                </p>
            </td>
        </tr>
    </table>
</body>
</html>
"""
        return html

    def _generate_schedule_section_html(
        self,
        title: str,
        items: list,
        border_color: str,
        bg_color: str
    ) -> str:
        """Generate HTML for a schedule section."""
        if not items:
            return ""

        items_html = ""
        for item in items:
            items_html += f"""
                <tr>
                    <td style="padding: 12px 15px; border-left: 4px solid {border_color}; background-color: {bg_color}; margin-bottom: 8px;">
                        <table cellpadding="0" cellspacing="0" width="100%">
                            <tr>
                                <td>
                                    <span style="font-weight: 700; color: #333f48;">{item.get("vaccine", "Unknown")}</span>
                                    <span style="margin-left: 10px; padding: 2px 8px; background-color: #ffffff; border-radius: 4px; font-size: 12px; color: #5f6b76;">
                                        {item.get("dose", "N/A")}
                                    </span>
                                </td>
                            </tr>
                            <tr>
                                <td style="padding-top: 5px; color: #5f6b76; font-size: 14px;">
                                    Due: {item.get("date", "N/A")}
                                    {f' &bull; {item.get("notes")}' if item.get("notes") else ''}
                                </td>
                            </tr>
                        </table>
                    </td>
                </tr>
                <tr><td style="height: 8px;"></td></tr>
            """

        return f"""
            <h3 style="margin: 20px 0 10px; color: {border_color}; font-size: 16px;">{title}</h3>
            <table cellpadding="0" cellspacing="0" width="100%">
                {items_html}
            </table>
        """

    def _generate_history_analysis_html(self, analysis: str) -> str:
        """Generate HTML for history analysis section."""
        return f"""
        <tr>
            <td style="padding: 0 40px 30px;">
                <table cellpadding="0" cellspacing="0" width="100%" style="background-color: #f7fafc; border-radius: 8px; border: 1px solid #e2e8f0;">
                    <tr>
                        <td style="padding: 20px;">
                            <h3 style="margin: 0 0 10px; color: #006D9C; font-size: 16px;">History Analysis</h3>
                            <p style="margin: 0; color: #5f6b76; font-size: 14px; line-height: 1.6;">
                                {analysis}
                            </p>
                        </td>
                    </tr>
                </table>
            </td>
        </tr>
        """

    def _generate_email_text(
        self,
        dog_name: str,
        dog_info: dict,
        schedule: dict,
        history_analysis: Optional[str]
    ) -> str:
        """Generate plain text email content."""
        lines = [
            f"VACCINATION SCHEDULE FOR {dog_name.upper()}",
            "=" * 50,
            "",
            "DOG INFORMATION",
            "-" * 20,
            f"Name: {dog_name}",
        ]

        if dog_info.get("breed"):
            lines.append(f"Breed: {dog_info['breed']}")
        lines.append(f"Age: {dog_info.get('age_weeks', 'N/A')} weeks ({dog_info.get('age_classification', '').title()})")
        lines.append(f"Birth Date: {dog_info.get('birth_date', 'N/A')}")
        lines.append("")

        # Schedule sections
        for section_name, section_key in [
            ("OVERDUE VACCINES", "overdue"),
            ("UPCOMING (Next 30 Days)", "upcoming"),
            ("FUTURE VACCINES", "future")
        ]:
            items = schedule.get(section_key, [])
            if items:
                lines.append(section_name)
                lines.append("-" * 20)
                for item in items:
                    lines.append(f"- {item.get('vaccine', 'Unknown')} ({item.get('dose', 'N/A')})")
                    lines.append(f"  Due: {item.get('date', 'N/A')}")
                    if item.get("notes"):
                        lines.append(f"  Notes: {item['notes']}")
                lines.append("")

        # History analysis
        if history_analysis:
            lines.append("HISTORY ANALYSIS")
            lines.append("-" * 20)
            lines.append(history_analysis)
            lines.append("")

        # Important notice
        lines.append("IMPORTANT NOTICE")
        lines.append("-" * 20)
        lines.append(IMPORTANT_NOTICE)
        lines.append("")

        lines.extend([
            "=" * 50,
            "Attachments:",
            "- PDF Schedule (for printing/saving)",
            "- ICS Calendar File (for Apple Calendar and other apps)",
            "",
            f"Generated on {datetime.now().strftime('%B %d, %Y at %I:%M %p')}",
            "Sent from Vaccine Scheduler"
        ])

        return "\n".join(lines)


    def send_contact_confirmation(self, to_email: str, name: str, subject: str) -> dict:
        """
        Send confirmation email to the user who submitted the contact form.

        Args:
            to_email: Recipient email address
            name: Name of the sender
            subject: Subject of their message

        Returns:
            dict with success status and message
        """
        html_content = f"""
<!DOCTYPE html>
<html>
<head>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>We've Received Your Message</title>
</head>
<body style="margin: 0; padding: 0; font-family: 'Segoe UI', Arial, sans-serif; background-color: #f7fafc; color: #333f48;">
    <table cellpadding="0" cellspacing="0" width="100%" style="max-width: 600px; margin: 0 auto; background-color: #ffffff;">
        <!-- Header -->
        <tr>
            <td style="background-color: #006D9C; padding: 30px 40px; text-align: center;">
                <h1 style="margin: 0; color: #ffffff; font-size: 24px; font-weight: 700;">
                    Thank You for Contacting Us
                </h1>
            </td>
        </tr>

        <!-- Content -->
        <tr>
            <td style="padding: 30px 40px;">
                <p style="margin: 0 0 20px; font-size: 16px; line-height: 1.6;">
                    Hi {name},
                </p>
                <p style="margin: 0 0 20px; font-size: 16px; line-height: 1.6;">
                    We have received your message regarding "<strong>{subject}</strong>" and will respond as soon as possible.
                </p>
                <p style="margin: 0 0 20px; font-size: 16px; line-height: 1.6;">
                    Our team typically responds within 1-2 business days.
                </p>
                <p style="margin: 0; font-size: 16px; line-height: 1.6;">
                    Thank you for reaching out to us!
                </p>
            </td>
        </tr>

        <!-- Footer -->
        <tr>
            <td style="background-color: #333f48; padding: 25px 40px; text-align: center;">
                <p style="margin: 0; color: rgba(255,255,255,0.7); font-size: 12px;">
                    PetVaxCalendar - Dog Vaccination Scheduler<br><br>
                    Questions or need help?<br>
                    <a href="mailto:{self._get_support_email()}" style="color: rgba(255,255,255,0.9);">{self._get_support_email()}</a>
                </p>
            </td>
        </tr>
    </table>
</body>
</html>
"""

        plain_content = f"""Thank You for Contacting Us

Hi {name},

We have received your message regarding "{subject}" and will respond as soon as possible.

Our team typically responds within 1-2 business days.

Thank you for reaching out to us!

---
PetVaxCalendar - Dog Vaccination Scheduler
"""

        try:
            response = self._send({
                "from": self.from_email,
                "to": [to_email],
                "subject": "We've Received Your Message - PetVaxCalendar",
                "html": html_content,
                "text": plain_content
            })

            return {
                'success': True,
                'message': "Confirmation email sent successfully",
                'id': response.get('id')
            }
        except Exception as e:
            return {
                'success': False,
                'message': str(e)
            }

    def send_contact_notification(
        self,
        name: str,
        email: str,
        subject: str,
        message: str
    ) -> dict:
        """
        Send notification email to admin about new contact form submission.

        Args:
            name: Name of the sender
            email: Email address of the sender
            subject: Subject of the message
            message: Message content

        Returns:
            dict with success status and message
        """
        admin_email = self._get_admin_email()
        if not admin_email:
            return {
                'success': False,
                'message': "Admin notification email not configured (set CONTACT_ADMIN_EMAIL)"
            }

        html_content = f"""
<!DOCTYPE html>
<html>
<head>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>New Contact Form Submission</title>
</head>
<body style="margin: 0; padding: 0; font-family: 'Segoe UI', Arial, sans-serif; background-color: #f7fafc; color: #333f48;">
    <table cellpadding="0" cellspacing="0" width="100%" style="max-width: 600px; margin: 0 auto; background-color: #ffffff;">
        <!-- Header -->
        <tr>
            <td style="background-color: #FF9C3B; padding: 20px 40px;">
                <h1 style="margin: 0; color: #ffffff; font-size: 20px; font-weight: 700;">
                    New Contact Form Submission
                </h1>
            </td>
        </tr>

        <!-- Details -->
        <tr>
            <td style="padding: 30px 40px;">
                <table cellpadding="0" cellspacing="0" width="100%" style="margin-bottom: 20px;">
                    <tr>
                        <td style="padding: 12px 0; border-bottom: 1px solid #e2e8f0;">
                            <strong style="color: #5f6b76;">From:</strong>
                            <span style="margin-left: 10px;">{name}</span>
                        </td>
                    </tr>
                    <tr>
                        <td style="padding: 12px 0; border-bottom: 1px solid #e2e8f0;">
                            <strong style="color: #5f6b76;">Email:</strong>
                            <a href="mailto:{email}" style="margin-left: 10px; color: #006D9C;">{email}</a>
                        </td>
                    </tr>
                    <tr>
                        <td style="padding: 12px 0; border-bottom: 1px solid #e2e8f0;">
                            <strong style="color: #5f6b76;">Subject:</strong>
                            <span style="margin-left: 10px;">{subject}</span>
                        </td>
                    </tr>
                </table>

                <h3 style="margin: 20px 0 10px; color: #333f48; font-size: 16px;">Message:</h3>
                <div style="background: #f7fafc; padding: 20px; border-radius: 8px; white-space: pre-wrap; line-height: 1.6;">
{message}
                </div>
            </td>
        </tr>

        <!-- Footer -->
        <tr>
            <td style="background-color: #333f48; padding: 20px 40px; text-align: center;">
                <p style="margin: 0; color: rgba(255,255,255,0.7); font-size: 12px;">
                    Sent from PetVaxCalendar Contact Form<br>
                    {datetime.now().strftime("%B %d, %Y at %I:%M %p")}<br><br>
                    Questions or need help?<br>
                    <a href="mailto:{self._get_support_email()}" style="color: rgba(255,255,255,0.9);">{self._get_support_email()}</a>
                </p>
            </td>
        </tr>
    </table>
</body>
</html>
"""

        plain_content = f"""NEW CONTACT FORM SUBMISSION
{'=' * 40}

From: {name}
Email: {email}
Subject: {subject}

MESSAGE:
{'-' * 20}
{message}

{'=' * 40}
Sent from PetVaxCalendar Contact Form
{datetime.now().strftime("%B %d, %Y at %I:%M %p")}
"""

        try:
            response = self._send({
                "from": self.from_email,
                "to": [admin_email],
                "reply_to": email,
                "subject": f"[Contact Form] {subject}",
                "html": html_content,
                "text": plain_content
            })

            return {
                'success': True,
                'message': "Admin notification sent successfully",
                'id': response.get('id')
            }
        except Exception as e:
            return {
                'success': False,
                'message': str(e)
            }

    def send_subscription_notification(
        self,
        user_email: str,
        username: str,
        plan: str,
        paypal_subscription_id: str,
    ) -> dict:
        """Send notification email to admin when a user subscribes."""
        admin_email = self._get_admin_email()
        if not admin_email:
            return {
                'success': False,
                'message': "Admin notification email not configured (set CONTACT_ADMIN_EMAIL)"
            }

        html_content = f"""
<!DOCTYPE html>
<html>
<head>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>New Subscription</title>
</head>
<body style="margin: 0; padding: 0; font-family: 'Segoe UI', Arial, sans-serif; background-color: #f7fafc; color: #333f48;">
    <table cellpadding="0" cellspacing="0" width="100%" style="max-width: 600px; margin: 0 auto; background-color: #ffffff;">
        <tr>
            <td style="background-color: #2AB57F; padding: 20px 40px;">
                <h1 style="margin: 0; color: #ffffff; font-size: 20px; font-weight: 700;">
                    New Subscription Activated
                </h1>
            </td>
        </tr>
        <tr>
            <td style="padding: 30px 40px;">
                <table cellpadding="0" cellspacing="0" width="100%" style="margin-bottom: 20px;">
                    <tr>
                        <td style="padding: 12px 0; border-bottom: 1px solid #e2e8f0;">
                            <strong style="color: #5f6b76;">User:</strong>
                            <span style="margin-left: 10px;">{username}</span>
                        </td>
                    </tr>
                    <tr>
                        <td style="padding: 12px 0; border-bottom: 1px solid #e2e8f0;">
                            <strong style="color: #5f6b76;">Email:</strong>
                            <a href="mailto:{user_email}" style="margin-left: 10px; color: #006D9C;">{user_email}</a>
                        </td>
                    </tr>
                    <tr>
                        <td style="padding: 12px 0; border-bottom: 1px solid #e2e8f0;">
                            <strong style="color: #5f6b76;">Plan:</strong>
                            <span style="margin-left: 10px;">{plan}</span>
                        </td>
                    </tr>
                    <tr>
                        <td style="padding: 12px 0; border-bottom: 1px solid #e2e8f0;">
                            <strong style="color: #5f6b76;">PayPal ID:</strong>
                            <span style="margin-left: 10px; font-family: monospace; font-size: 13px;">{paypal_subscription_id}</span>
                        </td>
                    </tr>
                </table>
            </td>
        </tr>
        <tr>
            <td style="background-color: #333f48; padding: 20px 40px; text-align: center;">
                <p style="margin: 0; color: rgba(255,255,255,0.7); font-size: 12px;">
                    PetVaxCalendar Admin Notification<br>
                    {datetime.now().strftime("%B %d, %Y at %I:%M %p")}<br><br>
                    Questions or need help?<br>
                    <a href="mailto:{self._get_support_email()}" style="color: rgba(255,255,255,0.9);">{self._get_support_email()}</a>
                </p>
            </td>
        </tr>
    </table>
</body>
</html>
"""

        plain_content = f"""NEW SUBSCRIPTION ACTIVATED
{'=' * 40}

User: {username}
Email: {user_email}
Plan: {plan}
PayPal ID: {paypal_subscription_id}

{'=' * 40}
PetVaxCalendar Admin Notification
{datetime.now().strftime("%B %d, %Y at %I:%M %p")}
"""

        try:
            response = self._send({
                "from": self.from_email,
                "to": [admin_email],
                "subject": f"[New Subscription] {username} - {plan}",
                "html": html_content,
                "text": plain_content
            })

            return {
                'success': True,
                'message': "Subscription notification sent successfully",
                'id': response.get('id')
            }
        except Exception as e:
            return {
                'success': False,
                'message': str(e)
            }

    def send_cancellation_notification(
        self,
        user_email: str,
        username: str,
        reason: str = '',
    ) -> dict:
        """Send notification email to admin when a user cancels their subscription."""
        admin_email = self._get_admin_email()
        if not admin_email:
            return {
                'success': False,
                'message': "Admin notification email not configured (set CONTACT_ADMIN_EMAIL)"
            }

        reason_display = reason if reason else 'No reason provided'

        html_content = f"""
<!DOCTYPE html>
<html>
<head>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>Subscription Cancelled</title>
</head>
<body style="margin: 0; padding: 0; font-family: 'Segoe UI', Arial, sans-serif; background-color: #f7fafc; color: #333f48;">
    <table cellpadding="0" cellspacing="0" width="100%" style="max-width: 600px; margin: 0 auto; background-color: #ffffff;">
        <tr>
            <td style="background-color: #E53E3E; padding: 20px 40px;">
                <h1 style="margin: 0; color: #ffffff; font-size: 20px; font-weight: 700;">
                    Subscription Cancelled
                </h1>
            </td>
        </tr>
        <tr>
            <td style="padding: 30px 40px;">
                <table cellpadding="0" cellspacing="0" width="100%" style="margin-bottom: 20px;">
                    <tr>
                        <td style="padding: 12px 0; border-bottom: 1px solid #e2e8f0;">
                            <strong style="color: #5f6b76;">User:</strong>
                            <span style="margin-left: 10px;">{username}</span>
                        </td>
                    </tr>
                    <tr>
                        <td style="padding: 12px 0; border-bottom: 1px solid #e2e8f0;">
                            <strong style="color: #5f6b76;">Email:</strong>
                            <a href="mailto:{user_email}" style="margin-left: 10px; color: #006D9C;">{user_email}</a>
                        </td>
                    </tr>
                    <tr>
                        <td style="padding: 12px 0; border-bottom: 1px solid #e2e8f0;">
                            <strong style="color: #5f6b76;">Reason:</strong>
                            <span style="margin-left: 10px;">{reason_display}</span>
                        </td>
                    </tr>
                </table>
            </td>
        </tr>
        <tr>
            <td style="background-color: #333f48; padding: 20px 40px; text-align: center;">
                <p style="margin: 0; color: rgba(255,255,255,0.7); font-size: 12px;">
                    PetVaxCalendar Admin Notification<br>
                    {datetime.now().strftime("%B %d, %Y at %I:%M %p")}<br><br>
                    Questions or need help?<br>
                    <a href="mailto:{self._get_support_email()}" style="color: rgba(255,255,255,0.9);">{self._get_support_email()}</a>
                </p>
            </td>
        </tr>
    </table>
</body>
</html>
"""

        plain_content = f"""SUBSCRIPTION CANCELLED
{'=' * 40}

User: {username}
Email: {user_email}
Reason: {reason_display}

{'=' * 40}
PetVaxCalendar Admin Notification
{datetime.now().strftime("%B %d, %Y at %I:%M %p")}
"""

        try:
            response = self._send({
                "from": self.from_email,
                "to": [admin_email],
                "subject": f"[Cancellation] {username} cancelled Pro Care",
                "html": html_content,
                "text": plain_content
            })

            return {
                'success': True,
                'message': "Cancellation notification sent successfully",
                'id': response.get('id')
            }
        except Exception as e:
            return {
                'success': False,
                'message': str(e)
            }

    def send_cancellation_confirmation_email(
        self,
        to_email: str,
        username: str,
        refunded: bool = False,
        refund_amount: str = None,
        refund_status: str = 'not_requested',
    ) -> dict:
        """Send cancellation confirmation email to the user."""
        display_name = username or to_email
        frontend_url = os.environ.get('FRONTEND_URL', 'https://app.petvaxcalendar.com')

        refund_row = ""
        refund_plain = ""
        if refunded and refund_amount:
            refund_row = f"""
                    <tr>
                        <td style="padding: 12px 20px; border-bottom: 1px solid #e2e8f0; color: #5f6b76; font-size: 14px; width: 40%;">Refund</td>
                        <td style="padding: 12px 20px; border-bottom: 1px solid #e2e8f0; font-size: 14px; font-weight: 600; color: #2AB57F;">{refund_amount}</td>
                    </tr>"""
            refund_plain = f"\nRefund: {refund_amount}"
        elif refund_status in ('pending', 'needs_review'):
            refund_message = ('Your refund is not yet confirmed. Cancellation is complete; '
                              'contact support for a refund status update.')
            refund_row = f"""
                    <tr>
                        <td style="padding: 12px 20px; color: #5f6b76;">Refund</td>
                        <td style="padding: 12px 20px; color: #333f48;">{refund_message}</td>
                    </tr>"""
            refund_plain = f"\nRefund: {refund_message}"

        html_content = f"""
<!DOCTYPE html>
<html>
<head>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>Subscription Cancelled</title>
</head>
<body style="margin: 0; padding: 0; font-family: 'Segoe UI', Arial, sans-serif; background-color: #f7fafc; color: #333f48;">
    <table cellpadding="0" cellspacing="0" width="100%" style="max-width: 600px; margin: 0 auto; background-color: #ffffff;">
        <!-- Header -->
        <tr>
            <td style="background-color: #E53E3E; padding: 30px 40px; text-align: center;">
                <h1 style="margin: 0; color: #ffffff; font-size: 24px; font-weight: 700;">
                    Subscription Cancelled
                </h1>
                <p style="margin: 10px 0 0; color: rgba(255,255,255,0.9); font-size: 14px;">
                    Your Pro Care plan has been cancelled
                </p>
            </td>
        </tr>

        <!-- Content -->
        <tr>
            <td style="padding: 30px 40px;">
                <p style="margin: 0 0 20px; font-size: 16px; line-height: 1.6;">
                    Hi {display_name},
                </p>
                <p style="margin: 0 0 25px; font-size: 16px; line-height: 1.6;">
                    We're sorry to see you go. Your <strong>Pro Care</strong> subscription has been successfully cancelled.
                </p>

                <!-- Cancellation Details -->
                <table cellpadding="0" cellspacing="0" width="100%" style="margin-bottom: 25px; border: 1px solid #e2e8f0; border-radius: 8px; overflow: hidden;">
                    <tr>
                        <td style="background-color: #f7fafc; padding: 12px 20px; font-weight: 600; font-size: 14px; color: #006D9C; border-bottom: 1px solid #e2e8f0;" colspan="2">
                            Cancellation Details
                        </td>
                    </tr>
                    <tr>
                        <td style="padding: 12px 20px; border-bottom: 1px solid #e2e8f0; color: #5f6b76; font-size: 14px; width: 40%;">Plan</td>
                        <td style="padding: 12px 20px; border-bottom: 1px solid #e2e8f0; font-size: 14px; font-weight: 600;">Pro Care</td>
                    </tr>
                    <tr>
                        <td style="padding: 12px 20px; border-bottom: 1px solid #e2e8f0; color: #5f6b76; font-size: 14px;">Status</td>
                        <td style="padding: 12px 20px; border-bottom: 1px solid #e2e8f0; font-size: 14px; font-weight: 600; color: #E53E3E;">Cancelled</td>
                    </tr>
                    <tr>
                        <td style="padding: 12px 20px; border-bottom: 1px solid #e2e8f0; color: #5f6b76; font-size: 14px;">Date</td>
                        <td style="padding: 12px 20px; border-bottom: 1px solid #e2e8f0; font-size: 14px;">{datetime.now().strftime("%B %d, %Y")}</td>
                    </tr>{refund_row}
                </table>

                <p style="margin: 0 0 20px; font-size: 14px; line-height: 1.6; color: #5f6b76;">
                    Your account has been downgraded to the free plan. You can still access your pets and vaccine records, but Pro features are no longer available.
                </p>

                <p style="margin: 0 0 25px; font-size: 14px; line-height: 1.6; color: #5f6b76;">
                    You can resubscribe at any time to regain access to all Pro features.
                </p>

                <!-- CTA Button -->
                <div style="text-align: center; margin: 30px 0 10px;">
                    <a href="{frontend_url}/home" style="display: inline-block; padding: 14px 32px; background-color: #006D9C; color: #ffffff; text-decoration: none; border-radius: 8px; font-size: 16px; font-weight: 600;">
                        Go to Your Dashboard
                    </a>
                </div>
            </td>
        </tr>

        <!-- Footer -->
        <tr>
            <td style="background-color: #333f48; padding: 25px 40px; text-align: center;">
                <p style="margin: 0; color: rgba(255,255,255,0.7); font-size: 12px;">
                    PetVaxCalendar - Dog Vaccination Scheduler<br><br>
                    Questions or need help?<br>
                    <a href="mailto:{self._get_support_email()}" style="color: rgba(255,255,255,0.9);">{self._get_support_email()}</a>
                </p>
            </td>
        </tr>
    </table>
</body>
</html>
"""

        plain_content = f"""SUBSCRIPTION CANCELLED
{'=' * 40}

Hi {display_name},

Your Pro Care subscription has been successfully cancelled.

CANCELLATION DETAILS
{'=' * 40}
Plan: Pro Care
Status: Cancelled
Date: {datetime.now().strftime("%B %d, %Y")}{refund_plain}

Your account has been downgraded to the free plan. You can still access your pets and vaccine records, but Pro features are no longer available.

You can resubscribe at any time to regain access to all Pro features.

Visit your dashboard: {frontend_url}/home

---
PetVaxCalendar - Dog Vaccination Scheduler
"""

        try:
            response = self._send({
                "from": self.from_email,
                "to": [to_email],
                "subject": "Your Pro Care Subscription Has Been Cancelled - PetVaxCalendar",
                "html": html_content,
                "text": plain_content
            })

            return {
                'success': True,
                'message': "Cancellation confirmation email sent successfully",
                'id': response.get('id')
            }
        except Exception as e:
            return {
                'success': False,
                'message': str(e)
            }

    def send_subscription_confirmation_email(
        self,
        to_email: str,
        username: str,
        plan: str,
        price: str,
        billing_cycle: str,
        period_start: str,
        period_end: str = None,
        is_promo: bool = False,
    ) -> dict:
        """
        Send subscription confirmation email to the user.

        Args:
            to_email: Recipient email address
            username: Username for personalization
            plan: Plan name (e.g., 'Pro Care')
            price: Display price (e.g., '$19.99')
            billing_cycle: Billing frequency (e.g., 'monthly', 'promo')
            period_start: Formatted start date string
            period_end: Formatted end/next billing date string (optional)
            is_promo: Whether subscription was activated via promo code

        Returns:
            dict with success status and message
        """
        display_name = username or to_email

        if is_promo:
            price_display = "Free (Promo Code)"
            billing_display = f"Promo &mdash; expires {period_end}" if period_end else "Promo"
            next_billing_label = "Expires"
            next_billing_value = period_end or "N/A"
        else:
            price_display = f"{price}/month"
            billing_display = "Monthly"
            next_billing_label = "Next Billing Date"
            next_billing_value = period_end or "Pending"

        html_content = f"""
<!DOCTYPE html>
<html>
<head>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>Welcome to Pro Care!</title>
</head>
<body style="margin: 0; padding: 0; font-family: 'Segoe UI', Arial, sans-serif; background-color: #f7fafc; color: #333f48;">
    <table cellpadding="0" cellspacing="0" width="100%" style="max-width: 600px; margin: 0 auto; background-color: #ffffff;">
        <!-- Header -->
        <tr>
            <td style="background-color: #2AB57F; padding: 30px 40px; text-align: center;">
                <h1 style="margin: 0; color: #ffffff; font-size: 24px; font-weight: 700;">
                    Welcome to Pro Care!
                </h1>
                <p style="margin: 10px 0 0; color: rgba(255,255,255,0.9); font-size: 14px;">
                    Your subscription is now active
                </p>
            </td>
        </tr>

        <!-- Content -->
        <tr>
            <td style="padding: 30px 40px;">
                <p style="margin: 0 0 20px; font-size: 16px; line-height: 1.6;">
                    Hi {display_name},
                </p>
                <p style="margin: 0 0 25px; font-size: 16px; line-height: 1.6;">
                    Thank you for subscribing to <strong>{plan}</strong>! Your account has been upgraded and all Pro features are now unlocked.
                </p>

                <!-- Subscription Details -->
                <table cellpadding="0" cellspacing="0" width="100%" style="margin-bottom: 25px; border: 1px solid #e2e8f0; border-radius: 8px; overflow: hidden;">
                    <tr>
                        <td style="background-color: #f7fafc; padding: 12px 20px; font-weight: 600; font-size: 14px; color: #006D9C; border-bottom: 1px solid #e2e8f0;" colspan="2">
                            Subscription Details
                        </td>
                    </tr>
                    <tr>
                        <td style="padding: 12px 20px; border-bottom: 1px solid #e2e8f0; color: #5f6b76; font-size: 14px; width: 40%;">Plan</td>
                        <td style="padding: 12px 20px; border-bottom: 1px solid #e2e8f0; font-size: 14px; font-weight: 600;">{plan}</td>
                    </tr>
                    <tr>
                        <td style="padding: 12px 20px; border-bottom: 1px solid #e2e8f0; color: #5f6b76; font-size: 14px;">Price</td>
                        <td style="padding: 12px 20px; border-bottom: 1px solid #e2e8f0; font-size: 14px; font-weight: 600;">{price_display}</td>
                    </tr>
                    <tr>
                        <td style="padding: 12px 20px; border-bottom: 1px solid #e2e8f0; color: #5f6b76; font-size: 14px;">Billing</td>
                        <td style="padding: 12px 20px; border-bottom: 1px solid #e2e8f0; font-size: 14px;">{billing_display}</td>
                    </tr>
                    <tr>
                        <td style="padding: 12px 20px; border-bottom: 1px solid #e2e8f0; color: #5f6b76; font-size: 14px;">Start Date</td>
                        <td style="padding: 12px 20px; border-bottom: 1px solid #e2e8f0; font-size: 14px;">{period_start}</td>
                    </tr>
                    <tr>
                        <td style="padding: 12px 20px; color: #5f6b76; font-size: 14px;">{next_billing_label}</td>
                        <td style="padding: 12px 20px; font-size: 14px;">{next_billing_value}</td>
                    </tr>
                </table>

                <!-- Features Unlocked -->
                <h3 style="margin: 0 0 15px; font-size: 16px; color: #333f48;">Features Now Unlocked</h3>
                <table cellpadding="0" cellspacing="0" width="100%" style="margin-bottom: 25px;">
                    <tr>
                        <td style="padding: 8px 0; font-size: 14px; line-height: 1.5;">
                            <span style="color: #2AB57F; font-weight: bold; margin-right: 8px;">&#10003;</span> Unlimited PDF exports
                        </td>
                    </tr>
                    <tr>
                        <td style="padding: 8px 0; font-size: 14px; line-height: 1.5;">
                            <span style="color: #2AB57F; font-weight: bold; margin-right: 8px;">&#10003;</span> Calendar sync (Google, Apple, Outlook)
                        </td>
                    </tr>
                    <tr>
                        <td style="padding: 8px 0; font-size: 14px; line-height: 1.5;">
                            <span style="color: #2AB57F; font-weight: bold; margin-right: 8px;">&#10003;</span> Automated email reminders
                        </td>
                    </tr>
                    <tr>
                        <td style="padding: 8px 0; font-size: 14px; line-height: 1.5;">
                            <span style="color: #2AB57F; font-weight: bold; margin-right: 8px;">&#10003;</span> Multi-pet dashboard
                        </td>
                    </tr>
                    <tr>
                        <td style="padding: 8px 0; font-size: 14px; line-height: 1.5;">
                            <span style="color: #2AB57F; font-weight: bold; margin-right: 8px;">&#10003;</span> AI-powered vaccine assistant
                        </td>
                    </tr>
                    <tr>
                        <td style="padding: 8px 0; font-size: 14px; line-height: 1.5;">
                            <span style="color: #2AB57F; font-weight: bold; margin-right: 8px;">&#10003;</span> Ad-free experience
                        </td>
                    </tr>
                </table>

                <!-- CTA Button -->
                <div style="text-align: center; margin: 30px 0 10px;">
                    <a href="{os.environ.get('FRONTEND_URL', 'https://app.petvaxcalendar.com')}/home" style="display: inline-block; padding: 14px 32px; background-color: #006D9C; color: #ffffff; text-decoration: none; border-radius: 8px; font-size: 16px; font-weight: 600;">
                        Go to Your Dashboard
                    </a>
                </div>
                {"" if is_promo else '<p style="margin: 20px 0 0; font-size: 12px; color: #a0aec0; text-align: center;">Your bank statement will show <strong>PETVAXCALENDAR.COM</strong></p>'}
            </td>
        </tr>

        <!-- Footer -->
        <tr>
            <td style="background-color: #333f48; padding: 25px 40px; text-align: center;">
                <p style="margin: 0; color: rgba(255,255,255,0.7); font-size: 12px;">
                    PetVaxCalendar - Dog Vaccination Scheduler<br><br>
                    Questions or need help?<br>
                    <a href="mailto:{self._get_support_email()}" style="color: rgba(255,255,255,0.9);">{self._get_support_email()}</a>
                </p>
            </td>
        </tr>
    </table>
</body>
</html>
"""

        if is_promo:
            plain_price = "Free (Promo Code)"
            plain_billing = f"Promo - expires {period_end}" if period_end else "Promo"
        else:
            plain_price = f"{price}/month"
            plain_billing = "Monthly"

        plain_content = f"""Welcome to Pro Care!

Hi {display_name},

Thank you for subscribing to {plan}! Your account has been upgraded and all Pro features are now unlocked.

SUBSCRIPTION DETAILS
{'=' * 40}
Plan: {plan}
Price: {plain_price}
Billing: {plain_billing}
Start Date: {period_start}
{next_billing_label}: {next_billing_value}

FEATURES NOW UNLOCKED
- Unlimited PDF exports
- Calendar sync (Google, Apple, Outlook)
- Automated email reminders
- Multi-pet dashboard
- AI-powered vaccine assistant
- Ad-free experience

Visit your dashboard: {os.environ.get('FRONTEND_URL', 'https://app.petvaxcalendar.com')}/home

---
PetVaxCalendar - Dog Vaccination Scheduler
"""

        try:
            response = self._send({
                "from": self.from_email,
                "to": [to_email],
                "subject": "Welcome to Pro Care! - PetVaxCalendar",
                "html": html_content,
                "text": plain_content
            })

            return {
                'success': True,
                'message': "Subscription confirmation email sent successfully",
                'id': response.get('id')
            }
        except Exception as e:
            return {
                'success': False,
                'message': str(e)
            }

    def send_contact_reply(self, to_email: str, name: str, original_subject: str, reply_message: str) -> dict:
        """
        Send a reply to a contact form submission.
        """
        html_content = f"""
<!DOCTYPE html>
<html>
<head>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>Re: {original_subject}</title>
</head>
<body style="margin: 0; padding: 0; font-family: 'Segoe UI', Arial, sans-serif; background-color: #f7fafc; color: #333f48;">
    <table cellpadding="0" cellspacing="0" width="100%" style="max-width: 600px; margin: 0 auto; background-color: #ffffff;">
        <tr>
            <td style="background-color: #006D9C; padding: 30px 40px; text-align: center;">
                <h1 style="margin: 0; color: #ffffff; font-size: 24px; font-weight: 700;">
                    Reply to Your Message
                </h1>
            </td>
        </tr>
        <tr>
            <td style="padding: 30px 40px;">
                <p style="margin: 0 0 20px; font-size: 16px; line-height: 1.6;">
                    Hi {name},
                </p>
                <p style="margin: 0 0 10px; font-size: 14px; color: #718096;">
                    Regarding your message about "<strong>{original_subject}</strong>":
                </p>
                <div style="background: #f7fafc; padding: 20px; border-radius: 8px; border-left: 4px solid #006D9C; margin: 20px 0; white-space: pre-wrap; line-height: 1.6; font-size: 15px;">
{reply_message}
                </div>
                <p style="margin: 20px 0 0; font-size: 14px; color: #718096; line-height: 1.6;">
                    If you have further questions, feel free to reply to this email or submit another message through our contact form.
                </p>
            </td>
        </tr>
        <tr>
            <td style="background-color: #333f48; padding: 25px 40px; text-align: center;">
                <p style="margin: 0; color: rgba(255,255,255,0.7); font-size: 12px;">
                    PetVaxCalendar - Dog Vaccination Scheduler<br><br>
                    Questions or need help?<br>
                    <a href="mailto:{self._get_support_email()}" style="color: rgba(255,255,255,0.9);">{self._get_support_email()}</a>
                </p>
            </td>
        </tr>
    </table>
</body>
</html>
"""

        plain_content = f"""Reply to Your Message

Hi {name},

Regarding your message about "{original_subject}":

{reply_message}

If you have further questions, feel free to reply to this email or submit another message through our contact form.

---
PetVaxCalendar - Dog Vaccination Scheduler
"""

        try:
            response = self._send({
                "from": self.from_email,
                "to": [to_email],
                "subject": f"Re: {original_subject} - PetVaxCalendar",
                "html": html_content,
                "text": plain_content
            })

            return {
                'success': True,
                'message': "Reply sent successfully",
                'id': response.get('id')
            }
        except Exception as e:
            return {
                'success': False,
                'message': str(e)
            }

    def send_password_reset_email(self, to_email: str, username: str, reset_url: str) -> dict:
        """
        Send password reset email with a secure link.

        Args:
            to_email: Recipient email address
            username: Username for personalization
            reset_url: Full URL to the password reset page with token

        Returns:
            dict with success status and message
        """
        display_name = username or to_email

        html_content = f"""
<!DOCTYPE html>
<html>
<head>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>Reset Your Password</title>
</head>
<body style="margin: 0; padding: 0; font-family: 'Segoe UI', Arial, sans-serif; background-color: #f7fafc; color: #333f48;">
    <table cellpadding="0" cellspacing="0" width="100%" style="max-width: 600px; margin: 0 auto; background-color: #ffffff;">
        <tr>
            <td style="background-color: #006D9C; padding: 30px 40px; text-align: center;">
                <h1 style="margin: 0; color: #ffffff; font-size: 24px; font-weight: 700;">
                    Reset Your Password
                </h1>
            </td>
        </tr>
        <tr>
            <td style="padding: 30px 40px;">
                <p style="margin: 0 0 20px; font-size: 16px; line-height: 1.6;">
                    Hi {display_name},
                </p>
                <p style="margin: 0 0 20px; font-size: 16px; line-height: 1.6;">
                    We received a request to reset your password. Click the button below to set a new password:
                </p>
                <div style="text-align: center; margin: 30px 0;">
                    <a href="{reset_url}" style="display: inline-block; padding: 14px 32px; background-color: #006D9C; color: #ffffff; text-decoration: none; border-radius: 8px; font-size: 16px; font-weight: 600;">
                        Reset Password
                    </a>
                </div>
                <p style="margin: 0 0 20px; font-size: 14px; line-height: 1.6; color: #5f6b76;">
                    This link expires in 1 hour. If you did not request a password reset, please ignore this email.
                </p>
                <p style="margin: 0; font-size: 12px; color: #a0aec0; line-height: 1.6;">
                    If the button doesn't work, copy and paste this URL into your browser:<br>
                    <span style="word-break: break-all;">{reset_url}</span>
                </p>
            </td>
        </tr>
        <tr>
            <td style="background-color: #333f48; padding: 25px 40px; text-align: center;">
                <p style="margin: 0; color: rgba(255,255,255,0.7); font-size: 12px;">
                    PetVaxCalendar - Dog Vaccination Scheduler<br><br>
                    Questions or need help?<br>
                    <a href="mailto:{self._get_support_email()}" style="color: rgba(255,255,255,0.9);">{self._get_support_email()}</a>
                </p>
            </td>
        </tr>
    </table>
</body>
</html>
"""

        plain_content = f"""Reset Your Password

Hi {display_name},

We received a request to reset your password. Visit the link below to set a new password:

{reset_url}

This link expires in 1 hour. If you did not request a password reset, please ignore this email.

---
PetVaxCalendar - Dog Vaccination Scheduler
"""

        try:
            response = self._send({
                "from": self.from_email,
                "to": [to_email],
                "subject": "Reset Your Password - PetVaxCalendar",
                "html": html_content,
                "text": plain_content
            })

            return {
                'success': True,
                'message': "Password reset email sent successfully",
                'id': response.get('id')
            }
        except Exception as e:
            return {
                'success': False,
                'message': str(e)
            }

    def send_otp_email(self, to_email: str, otp: str, username: str = '', verification_url: Optional[str] = None) -> dict:
        """
        Send OTP verification email for account registration.

        Args:
            to_email: Recipient email address
            otp: 6-digit OTP code
            username: Username for personalization

        Returns:
            dict with success status and message
        """
        from html import escape
        display_name = escape(username or to_email)
        link_html = ''
        link_text = ''
        if verification_url:
            link_html = f'<p>Open this link in the browser where you are signed in, then confirm your email.</p><p style="text-align:center"><a style="display:inline-block;background:#006D9C;color:white;padding:14px 24px;border-radius:8px;text-decoration:none" href="{escape(verification_url, quote=True)}">Verify My Email Address</a></p><p>Link expires in 30 minutes. Alternatively, use the code below.</p>'
            link_text = f'Open in your signed-in browser and confirm: {verification_url}\nLink expires in 30 minutes. Alternatively, use the code below.\n'

        html_content = f"""
<!DOCTYPE html>
<html>
<head>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>Verify Your Email</title>
</head>
<body style="margin: 0; padding: 0; font-family: 'Segoe UI', Arial, sans-serif; background-color: #f7fafc; color: #333f48;">
    <table cellpadding="0" cellspacing="0" width="100%" style="max-width: 600px; margin: 0 auto; background-color: #ffffff;">
        <!-- Header -->
        <tr>
            <td style="background-color: #006D9C; padding: 30px 40px; text-align: center;">
                <h1 style="margin: 0; color: #ffffff; font-size: 24px; font-weight: 700;">
                    Verify Your Email
                </h1>
            </td>
        </tr>

        <!-- Content -->
        <tr>
            <td style="padding: 30px 40px;">
                <p style="margin: 0 0 20px; font-size: 16px; line-height: 1.6;">
                    Hi {display_name},
                </p>
                <p style="margin: 0 0 20px; font-size: 16px; line-height: 1.6;">
                    {link_html}
                    Your verification code is:
                </p>
                <div style="text-align: center; margin: 30px 0;">
                    <span style="font-size: 36px; font-weight: 700; letter-spacing: 8px; color: #006D9C; background-color: #f7fafc; padding: 15px 30px; border-radius: 8px; border: 2px solid #006D9C;">
                        {otp}
                    </span>
                </div>
                <p style="margin: 0 0 20px; font-size: 14px; line-height: 1.6; color: #5f6b76;">
                    This code expires in 1 hour. If you did not request this, please ignore this email.
                </p>
            </td>
        </tr>

        <!-- Footer -->
        <tr>
            <td style="background-color: #333f48; padding: 25px 40px; text-align: center;">
                <p style="margin: 0; color: rgba(255,255,255,0.7); font-size: 12px;">
                    PetVaxCalendar - Dog Vaccination Scheduler<br><br>
                    Questions or need help?<br>
                    <a href="mailto:{self._get_support_email()}" style="color: rgba(255,255,255,0.9);">{self._get_support_email()}</a>
                </p>
            </td>
        </tr>
    </table>
</body>
</html>
"""

        plain_content = f"""Verify Your Email

Hi {display_name},

{link_text}
Your verification code is: {otp}

This code expires in 1 hour. If you did not request this, please ignore this email.

---
PetVaxCalendar - Dog Vaccination Scheduler
"""

        try:
            response = self._send({
                "from": self.from_email,
                "to": [to_email],
                "subject": "Verify Your Email - PetVaxCalendar",
                "html": html_content,
                "text": plain_content
            })

            return {
                'success': True,
                'message': "OTP email sent successfully",
                'id': response.get('id')
            }
        except Exception as e:
            return {
                'success': False,
                'message': str(e)
            }


# Create singleton instance
email_service = EmailService() if os.environ.get('RESEND_API_KEY') else None
