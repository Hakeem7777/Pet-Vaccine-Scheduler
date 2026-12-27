import { useState } from 'react';
import { Link, useNavigate } from 'react-router-dom';
import { useAuth } from '../context/AuthContext';
import client from '../api/client';
import { trackEvent } from '../utils/analytics';

export default function VerifyEmailLinkPage() {
  const { user, isLoading, refreshUser } = useAuth();
  const navigate = useNavigate();
  const [token] = useState(() => new URLSearchParams(window.location.hash.slice(1)).get('token') || '');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [done, setDone] = useState(false);

  async function confirm() {
    setBusy(true);
    setError('');
    try {
      await client.post('/auth/verify-email-link/', { token });
      window.history.replaceState(null, '', '/verify-email');
      await refreshUser();
      setDone(true);
      trackEvent('email_verified', { method: 'link' });
      let destination = null;
      try {
        const key = 'pvc_verify_return_' + user.id;
        const saved = JSON.parse(localStorage.getItem(key) || 'null');
        localStorage.removeItem(key);
        if (saved && saved.expires > Date.now() && /^\/(pricing|home|dashboard|dogs\/[0-9]+)$/.test(saved.path)) destination = saved.path;
      } catch {}
      if (destination) navigate(destination, { replace: true });
    } catch {
      setError('Unable to verify this link. Open it in the browser where you registered, or request a new verification email.');
    } finally {
      setBusy(false);
    }
  }

  return <main className="auth-form" style={{maxWidth: 520, margin: '4rem auto', padding: '2rem'}}>
    <h2>{done ? 'Email verified!' : 'Confirm your email address'}</h2>
    {isLoading ? <p>Checking your session…</p> : done ? <>
      <p>Your email is confirmed. You can continue exploring your schedule or Pro Care.</p>
      <button className="btn btn-primary" onClick={() => navigate('/pricing')}>Explore Pro Care</button>
      <p><Link to="/home">Return to My Pets</Link></p>
    </> : !user ? <p>Open the original email link in the browser where you signed in to PetVaxCalendar. You can also sign in and use the six-digit code from your email. <Link to="/login">Sign in</Link></p> : <>
      <p>Confirm email ownership for <strong>{user.email}</strong>. This will not start a payment.</p>
      {error && <p role="alert">{error}</p>}
      <button className="btn btn-primary" disabled={busy || !token || user.email_verified} onClick={confirm}>{busy ? 'Confirming…' : 'Confirm My Email'}</button>
      <p><Link to="/home">Return to My Pets</Link></p>
    </>}
  </main>;
}
