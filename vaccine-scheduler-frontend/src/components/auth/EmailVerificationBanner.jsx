import { useState } from 'react';
import { useAuth } from '../../context/AuthContext';
import OTPVerificationForm from './OTPVerificationForm';
import './EmailVerificationBanner.css';

export default function EmailVerificationBanner({ required = false }) {
  const { user } = useAuth();
  const [open, setOpen] = useState(false);
  const [dismissed, setDismissed] = useState(false);
  const key = 'pvc_verify_dismissed_' + user?.id;
  let sessionDismissed = false;
  try { sessionDismissed = sessionStorage.getItem(key) === '1'; } catch {}
  if (!user || user.email_verified !== false || (!required && (dismissed || sessionDismissed))) return null;

  function dismiss() {
    try { sessionStorage.setItem(key, '1'); } catch {}
    setDismissed(true);
    setOpen(false);
  }

  return (
    <section className="pvc-verification" aria-label="Email verification">
      <div className="pvc-verification__row">
        <div>
          <strong>Verify your email address</strong>
          <p>{required ? 'Please verify your email before subscribing. You can still explore our plans.' : 'Confirm your email to secure your account and enable eligible vaccination reminders.'}</p>
        </div>
        <div className="pvc-verification__actions">
          <button type="button" className="btn btn-primary btn-sm" aria-expanded={open} onClick={() => setOpen(!open)}>{open ? 'Close' : 'Verify Email'}</button>
          {!required && <button type="button" className="btn btn-outline btn-sm" onClick={dismiss}>Remind me later</button>}
        </div>
      </div>
      {open && <OTPVerificationForm email={user.email} embedded onSuccess={() => setOpen(false)} />}
    </section>
  );
}
