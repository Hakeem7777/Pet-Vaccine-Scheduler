import { useState, useEffect, useRef } from 'react';
import { trackEvent } from '../../utils/analytics';
import { useAuth } from '../../context/AuthContext';
import OTPVerificationForm from './OTPVerificationForm';
import './EmailVerificationBanner.css';

export default function EmailVerificationBanner({ required = false, requested = false, onRequestClose }) {
  const { user, resendOTP } = useAuth();
  const [open, setOpen] = useState(false);
  const [dismissed, setDismissed] = useState(false);
  const dialog = useRef(null);
  const visible = open;
  const [sending, setSending] = useState(false);
  const [initialResult, setInitialResult] = useState(null);
  const inFlight = useRef(false);
  const handledRequest = useRef(false);
  async function sendAndOpen() {
    if (inFlight.current || open || !user || user.email_verified !== false) return;
    inFlight.current = true;
    setSending(true);
    try {
      const data = await resendOTP(user.email);
      setInitialResult({ message: data.message, cooldown: 60 });
    } catch (err) {
      setInitialResult({ error: err.response?.data?.detail || 'Unable to send verification email. Please try again.', cooldown: err.response?.status === 429 ? 60 : 0 });
    } finally {
      inFlight.current = false;
      setSending(false);
      setOpen(true);
    }
  }
  useEffect(() => {
    if (!requested) handledRequest.current = false;
    else if (!handledRequest.current) {
      handledRequest.current = true;
      void sendAndOpen();
    }
  }, [requested]);
  useEffect(() => {
    if (visible && dialog.current && !dialog.current.open) {
      try {
        const path = window.location.pathname;
        if (/^\/(pricing|home|dashboard|dogs\/[0-9]+)$/.test(path) && user?.id) {
          localStorage.setItem('pvc_verify_return_' + user.id, JSON.stringify({ path, expires: Date.now() + 1800000 }));
        }
      } catch {}
      dialog.current.showModal();
    }
    if (!visible && dialog.current?.open) dialog.current.close();
  }, [visible, user?.email_verified]);
  function close() {
    setOpen(false);
    onRequestClose?.();
  }
  function start() {
    trackEvent('verification_started', { source: required ? 'pricing' : 'account_banner' });
    void sendAndOpen();
  }
  const key = 'pvc_verify_dismissed_' + user?.id;
  let sessionDismissed = false;
  try { sessionDismissed = sessionStorage.getItem(key) === '1'; } catch {}
  if (!user || user.email_verified !== false || (!required && (dismissed || sessionDismissed))) return null;

  function dismiss() {
    try { sessionStorage.setItem(key, '1'); } catch {}
    setDismissed(true);
    close();
  }

  return (
    <section className="pvc-verification" aria-label="Email verification">
      <div className="pvc-verification__row">
        <div>
          <strong>Verify your email address</strong>
          <p>{required ? 'Please verify your email before subscribing. You can still explore our plans.' : 'Confirm your email to secure your account and enable eligible vaccination reminders.'}</p>
        </div>
        <div className="pvc-verification__actions">
          <button type="button" className="btn btn-primary btn-sm" aria-haspopup="dialog" onClick={start} disabled={sending} aria-busy={sending}>{sending ? 'Sending verification email…' : required ? 'Get Started with Pro Care' : 'Verify Email'}</button>
          {!required && <button type="button" className="btn btn-outline btn-sm" onClick={dismiss}>Remind me later</button>}
        </div>
      </div>
      <dialog ref={dialog} className="pvc-verification-dialog" aria-label="Verify your email" onCancel={close} onClose={close}>
        {visible && <><button type="button" className="pvc-verification-close" aria-label="Close verification" onClick={close}>×</button>
        <OTPVerificationForm email={user.email} embedded checkout={required} initialResult={initialResult} onSuccess={close} />
        <button type="button" className="btn btn-outline pvc-verification-later" onClick={close}>Maybe later</button></>}
      </dialog>
    </section>
  );
}
