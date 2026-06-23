import json
import logging
import os
import smtplib
import urllib.request
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from typing import Optional
logger = logging.getLogger(__name__)

def send_verification_email(to_email: str, username: str, code: str) -> bool:
    """Send a registration verification email containing a 6-digit code.
    
    Checks Resend/SendGrid APIs first, then falls back to SMTP.
    If no credentials are set, logs code to console for local testing.
    """
    subject = "Verify Your Email - Vortex Chat"
    html_content = f"""
    <div style="font-family: 'Segoe UI', Tahoma, Geneva, Verdana, sans-serif; background-color: #1A1D21; color: #E6EDF3; padding: 30px; border-radius: 10px; max-width: 500px; margin: auto; border: 1px solid #2D3035;">
      <h2 style="color: #B088F9; border-bottom: 1px solid #3A3D42; padding-bottom: 10px; margin-top: 0;">Verify Your Email - Vortex Chat</h2>
      <p style="font-size: 16px; color: #E6EDF3;">Hello <strong>{username}</strong>,</p>
      <p style="font-size: 15px; line-height: 1.5; color: #C9D1D9;">Thank you for registering at Vortex. To complete your signup and log in to your workspace, please use the following 6-digit verification code:</p>
      <div style="background-color: #2D3139; border: 1px solid #4A4F5A; padding: 15px; border-radius: 8px; text-align: center; margin: 20px 0;">
        <span style="font-size: 32px; font-weight: bold; letter-spacing: 5px; color: #D4A017;">{code}</span>
      </div>
      <p style="font-size: 13px; color: #8B949E; line-height: 1.4;">If you did not request this code, you can safely ignore this email.</p>
    </div>
    """
    return _send_email_dispatch(to_email, subject, html_content, code, "Registration Verification")

def send_login_otp_email(to_email: str, username: str, code: str) -> bool:
    """Send a 2-factor authentication login OTP email.
    
    Checks Resend/SendGrid APIs first, then falls back to SMTP.
    If no credentials are set, logs code to console for local testing.
    """
    subject = "Your 2FA Login Code - Vortex Chat"
    html_content = f"""
    <div style="font-family: 'Segoe UI', Tahoma, Geneva, Verdana, sans-serif; background-color: #1A1D21; color: #E6EDF3; padding: 30px; border-radius: 10px; max-width: 500px; margin: auto; border: 1px solid #2D3035;">
      <h2 style="color: #B088F9; border-bottom: 1px solid #3A3D42; padding-bottom: 10px; margin-top: 0;">2FA Authentication Code</h2>
      <p style="font-size: 16px; color: #E6EDF3;">Hello <strong>{username}</strong>,</p>
      <p style="font-size: 15px; line-height: 1.5; color: #C9D1D9;">You are attempting to log in to Vortex Chat. Please use the following 6-digit login verification code:</p>
      <div style="background-color: #2D3139; border: 1px solid #4A4F5A; padding: 15px; border-radius: 8px; text-align: center; margin: 20px 0;">
        <span style="font-size: 32px; font-weight: bold; letter-spacing: 5px; color: #D4A017;">{code}</span>
      </div>
      <p style="font-size: 13px; color: #FFBB44; line-height: 1.4;"><strong>Important:</strong> This code will expire in 5 minutes. Do not share this code with anyone.</p>
    </div>
    """
    return _send_email_dispatch(to_email, subject, html_content, code, "Login OTP")

def _send_email_dispatch(to_email: str, subject: str, html_body: str, code: str, context: str) -> bool:
    """Dispatches email sending across APIs or SMTP; falls back to logging the code to console."""
    # Try Resend
    if os.getenv("RESEND_API_KEY"):
        if _send_via_resend(to_email, subject, html_body):
            return True
            
    # Try SendGrid
    if os.getenv("SENDGRID_API_KEY"):
        if _send_via_sendgrid(to_email, subject, html_body):
            return True

    # Try SMTP
    if os.getenv("EMAIL_HOST") and os.getenv("EMAIL_USER") and os.getenv("EMAIL_PASSWORD"):
        if _send_via_smtp(to_email, subject, html_body):
            return True

    # Fallback/Development mode
    logger.info(f"\n========================================================"
                f"\n[DEVELOPMENT BYPASS] {context} Code for email: {to_email}"
                f"\nCODE: {code}"
                f"\n========================================================\n")
    return False

def _send_via_resend(to_email: str, subject: str, html_body: str) -> bool:
    api_key = os.getenv("RESEND_API_KEY")
    url = "https://api.resend.com/emails"
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json"
    }
    sender = os.getenv("EMAIL_USER") or "onboarding@resend.dev"
    data = {
        "from": f"Vortex Chat <{sender}>" if "@" in sender else sender,
        "to": [to_email],
        "subject": subject,
        "html": html_body
    }
    try:
        req = urllib.request.Request(url, data=json.dumps(data).encode('utf-8'), headers=headers, method="POST")
        with urllib.request.urlopen(req) as response:
            res = json.loads(response.read().decode('utf-8'))
            logger.info(f"Email sent via Resend API. ID: {res.get('id')}")
            return True
    except Exception as e:
        logger.error(f"Failed to send email via Resend: {e}")
        return False

def _send_via_sendgrid(to_email: str, subject: str, html_body: str) -> bool:
    api_key = os.getenv("SENDGRID_API_KEY")
    url = "https://api.sendgrid.com/v3/mail/send"
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json"
    }
    sender = os.getenv("EMAIL_USER") or "no-reply@vortexchat.com"
    data = {
        "personalizations": [{"to": [{"email": to_email}]}],
        "from": {"email": sender, "name": "Vortex Chat"},
        "subject": subject,
        "content": [{"type": "text/html", "value": html_body}]
    }
    try:
        req = urllib.request.Request(url, data=json.dumps(data).encode('utf-8'), headers=headers, method="POST")
        with urllib.request.urlopen(req):
            logger.info("Email sent via SendGrid API.")
            return True
    except Exception as e:
        logger.error(f"Failed to send email via SendGrid: {e}")
        return False

def _send_via_smtp(to_email: str, subject: str, html_body: str) -> bool:
    host = os.getenv("EMAIL_HOST")
    port_str = os.getenv("EMAIL_PORT", "587")
    user = os.getenv("EMAIL_USER")
    password = os.getenv("EMAIL_PASSWORD")
    
    try:
        port = int(port_str)
    except ValueError:
        port = 587
        
    msg = MIMEMultipart()
    msg['From'] = f"Vortex Chat <{user}>"
    msg['To'] = to_email
    msg['Subject'] = subject
    msg.attach(MIMEText(html_body, 'html'))
    
    try:
        if port == 465:
            server = smtplib.SMTP_SSL(host, port)
        else:
            server = smtplib.SMTP(host, port)
            server.starttls()
            
        server.login(user, password)
        server.send_message(msg)
        server.quit()
        logger.info(f"Email sent successfully to {to_email} via SMTP")
        return True
    except Exception as e:
        logger.error(f"Failed to send email via SMTP: {e}")
        return False

def send_admin_approval_email(to_email: str, username: str, company_name: str) -> bool:
    """Send an email notifying the admin that their registration request has been approved."""
    subject = "Workspace Admin Request Approved - Vortex Chat"
    html_content = f"""
    <div style="font-family: 'Segoe UI', Tahoma, Geneva, Verdana, sans-serif; background-color: #1A1D21; color: #E6EDF3; padding: 30px; border-radius: 10px; max-width: 500px; margin: auto; border: 1px solid #2D3035;">
      <h2 style="color: #23D160; border-bottom: 1px solid #3A3D42; padding-bottom: 10px; margin-top: 0;">Request Approved!</h2>
      <p style="font-size: 16px; color: #E6EDF3;">Hello <strong>{username}</strong>,</p>
      <p style="font-size: 15px; line-height: 1.5; color: #C9D1D9;">Your request to become an administrator for the workspace <strong>{company_name}</strong> has been approved.</p>
      <p style="font-size: 15px; line-height: 1.5; color: #C9D1D9;">You can now log in to the application and begin managing your assigned channels.</p>
    </div>
    """
    return _send_email_dispatch(to_email, subject, html_content, "APPROVED", "Admin Request Approved")

def send_admin_rejection_email(to_email: str, username: str, company_name: str, reason: Optional[str] = None) -> bool:
    """Send an email notifying the admin that their registration request was rejected."""
    subject = "Workspace Admin Request Rejected - Vortex Chat"
    reason_str = f"<p style='font-size: 15px; color: #FF3860;'><strong>Reason:</strong> {reason}</p>" if reason else ""
    html_content = f"""
    <div style="font-family: 'Segoe UI', Tahoma, Geneva, Verdana, sans-serif; background-color: #1A1D21; color: #E6EDF3; padding: 30px; border-radius: 10px; max-width: 500px; margin: auto; border: 1px solid #2D3035;">
      <h2 style="color: #FF3860; border-bottom: 1px solid #3A3D42; padding-bottom: 10px; margin-top: 0;">Request Rejected</h2>
      <p style="font-size: 16px; color: #E6EDF3;">Hello <strong>{username}</strong>,</p>
      <p style="font-size: 15px; line-height: 1.5; color: #C9D1D9;">Your request to become an administrator for the workspace <strong>{company_name}</strong> has been rejected.</p>
      {reason_str}
    </div>
    """
    return _send_email_dispatch(to_email, subject, html_content, "REJECTED", "Admin Request Rejected")
