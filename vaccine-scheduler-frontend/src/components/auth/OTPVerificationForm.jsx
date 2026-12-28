import { trackEvent } from '../../utils/analytics';
import { useState, useEffect, useRef } from 'react';
import { Link } from 'react-router-dom';
import { useAuth } from '../../context/AuthContext';

function OTPVerificationForm({ email, onSuccess, embedded = false, checkout = false, initialResult = null }) {
  const { verifyOTP, resendOTP } = useAuth();
  const [otp, setOtp] = useState('');
  const [error, setError] = useState(initialResult?.error || '');
  const [isLoading, setIsLoading] = useState(false);
  const [resendMessage, setResendMessage] = useState(initialResult?.message || '');
  const [resendCooldown, setResendCooldown] = useState(initialResult?.cooldown || 0);
  const [sendingEmail, setSendingEmail] = useState(false);
  const sendingRef = useRef(false);

  useEffect(() => {
    if (resendCooldown > 0) {
      const timer = setTimeout(() => setResendCooldown(resendCooldown - 1), 1000);
      return () => clearTimeout(timer);
    }
  }, [resendCooldown]);

  async function handleSubmit(e) {
    e.preventDefault();
    setError('');
    setIsLoading(true);

    try {
      await verifyOTP(email, otp);
      trackEvent('email_verified', { method: 'otp' });
      onSuccess?.();
    } catch (err) {
      setError(err.response?.data?.detail || 'Verification failed. Please try again.');
    } finally {
      setIsLoading(false);
    }
  }

  async function handleResend() {
    if (resendCooldown > 0 || sendingRef.current) return;
    sendingRef.current = true;
    setSendingEmail(true);
    setError('');
    setResendMessage('');

    try {
      const data = await resendOTP(email);
      setResendMessage(data.message || 'A new code has been sent.');
      setResendCooldown(60);
      setOtp('');
    } catch (err) {
      setError(err.response?.data?.detail || 'Failed to send verification email.');
      if (err.response?.status === 429) setResendCooldown(60);
    } finally {
      sendingRef.current = false;
      setSendingEmail(false);
    }
  }

  return (
    <form onSubmit={handleSubmit} className="auth-form">
      <h2>Verify Your Email</h2>

      <p style={{ textAlign: 'center', color: '#5f6b76', marginBottom: '1.5rem' }}>
        {checkout ? 'Open the verification link in your email to unlock checkout, or enter the six-digit code below.' : 'Open the verification link in your email, or enter the six-digit code below.'}<br />
        <strong>{email}</strong>
      </p>

      {error && <div className="error-message" role="alert">{error}</div>}
      {resendMessage && (
        <div className="success-message" style={{
          backgroundColor: '#F0FFF4',
          color: '#2AB57F',
          padding: '0.75rem 1rem',
          borderRadius: '8px',
          marginBottom: '1rem',
          border: '1px solid #2AB57F',
        }}>
          {resendMessage}
        </div>
      )}

      {embedded && <button type="button" className="btn btn-primary" onClick={handleResend} disabled={sendingEmail || resendCooldown > 0} aria-busy={sendingEmail}>{sendingEmail ? 'Sending verification email…' : resendCooldown > 0 ? `Send again in ${resendCooldown}s` : 'Resend Verification Email'}</button>}

      <div className="form-group">
        <label htmlFor="otp">Verification Code</label>
        <input
          type="text"
          id="otp"
          name="otp"
          value={otp}
          onChange={(e) => {
            const val = e.target.value.replace(/\D/g, '').slice(0, 6);
            setOtp(val);
          }}
          placeholder="000000"
          required
          maxLength={6}
          style={{ textAlign: 'center', fontSize: '1.5rem', letterSpacing: '0.5rem' }}
          autoComplete="one-time-code"
          inputMode="numeric"
        />
      </div>

      <button type="submit" className="btn btn-primary" disabled={isLoading || otp.length !== 6}>
        {isLoading ? 'Verifying...' : checkout ? 'Verify & Continue' : 'Verify'}
      </button>

      {!embedded && <p className="auth-link">
        Didn't receive the email?{' '}
        <button
          type="button"
          onClick={handleResend}
          disabled={sendingEmail || resendCooldown > 0}
          style={{
            background: 'none',
            border: 'none',
            color: resendCooldown > 0 ? '#999' : 'var(--color-primary)',
            cursor: resendCooldown > 0 ? 'default' : 'pointer',
            textDecoration: 'underline',
            padding: 0,
            font: 'inherit',
          }}
        >
          {sendingEmail ? 'Sending…' : resendCooldown > 0 ? `Resend in ${resendCooldown}s` : 'Resend email'}
        </button>
      </p>}

      {!embedded && <p className="auth-link">
        <Link to="/signup">Back to registration</Link>
      </p>}
    </form>
  );
}

export default OTPVerificationForm;
