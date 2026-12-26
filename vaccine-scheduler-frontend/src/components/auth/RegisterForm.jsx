import { trackEvent } from '../../utils/analytics';
import { useEffect, useState } from 'react';
import { Link, useNavigate } from 'react-router-dom';
import { useAuth } from '../../context/AuthContext';

function RegisterForm({ onSuccess }) {
  const { register } = useAuth();
  const navigate = useNavigate();

  const [formData, setFormData] = useState({
    email: '',
    password: '',
    referral_code: '',
  });

  const [showPassword, setShowPassword] = useState(false);
  const [showReferral, setShowReferral] = useState(false);
  const [errors, setErrors] = useState({});
  const [isLoading, setIsLoading] = useState(false);

  useEffect(() => {
    const params = new URLSearchParams(window.location.search);

    let existingAttribution = {};

    try {
      existingAttribution = JSON.parse(
        localStorage.getItem('pvc_marketing_attribution') || '{}'
      );
    } catch {
      existingAttribution = {};
    }

    const attribution = {
      utm_source:
        params.get('utm_source') ||
        existingAttribution.utm_source ||
        '',
      utm_medium:
        params.get('utm_medium') ||
        existingAttribution.utm_medium ||
        '',
      utm_campaign:
        params.get('utm_campaign') ||
        existingAttribution.utm_campaign ||
        '',
      utm_content:
        params.get('utm_content') ||
        existingAttribution.utm_content ||
        '',
      landing_page:
        existingAttribution.landing_page ||
        '',
      captured_at:
        existingAttribution.captured_at ||
        new Date().toISOString(),
    };

    if (
      attribution.utm_source ||
      attribution.utm_medium ||
      attribution.utm_campaign ||
      attribution.utm_content
    ) {
      localStorage.setItem(
        'pvc_marketing_attribution',
        JSON.stringify(attribution)
      );
    }
  }, []);

  function handleChange(e) {
    const { name, value } = e.target;

    setFormData((prev) => ({
      ...prev,
      [name]: value,
    }));

    if (errors[name]) {
      setErrors((prev) => ({
        ...prev,
        [name]: null,
      }));
    }
  }

  async function handleSubmit(e) {
    e.preventDefault();
    setErrors({});
    setIsLoading(true);

    try {
      const result = await register({
        ...formData,
        username: formData.email.split('@')[0].slice(0, 150) || 'Dog owner',
        password_confirm: formData.password,
        defer_verification: true,
      });

      let attribution = {};

      try {
        attribution = JSON.parse(
          localStorage.getItem('pvc_marketing_attribution') || '{}'
        );
      } catch {
        attribution = {};
      }

      trackEvent('registration_submitted', {
          method: 'email',
          source: attribution.utm_source || 'direct',
          medium: attribution.utm_medium || '',
          campaign: attribution.utm_campaign || '',
          content: attribution.utm_content || '',
        });

      localStorage.setItem(
        'pvc_registration_attribution',
        JSON.stringify({
          ...attribution,
          email: formData.email,
          registration_submitted_at: new Date().toISOString(),
        })
      );

      if (result.user) {
        trackEvent('sign_up', { method: 'email' });
        navigate('/home', { replace: true });
        return;
      }

      navigate('/verify-otp', {
        state: {
          email: formData.email,
          attribution,
        },
      });

    } catch (err) {
      if (err.response?.data) {
        const data = err.response.data;

        if (data.detail) {
          setErrors({
            general: data.detail,
          });
        } else {
          setErrors(data);
        }
      } else {
        setErrors({
          general: 'Registration failed. Please try again.',
        });
      }
    } finally {
      setIsLoading(false);
    }
  }

  return (
    <form
      onSubmit={handleSubmit}
      className="auth-form auth-form--register"
    >
      <div className="auth-form-logo" height="55px">
        <img
          src="/logoBanner.png"
          alt="PetVaxCalendar"
        />
      </div>

      <h2>Create Your Free Account</h2>

      <p className="auth-form-subtitle">
        Create a personalized vaccination schedule for your dog. No credit card required.
      </p>

      {(errors.general || errors.username || errors.password_confirm || errors.non_field_errors || errors.referral_code) && (
        <div className="error-message">
          {errors.general || errors.username || errors.password_confirm || errors.non_field_errors || errors.referral_code}
        </div>
      )}

      <div className="form-row" style={{ display: "block" }}>
        <div className="form-group" style={{ width: "100%", maxWidth: "none" }}>
          <label htmlFor="email">
            Email*
          </label>

          <input
            type="email"
            id="email"
            name="email"
            placeholder="Enter your email"
            autoComplete="email"
            value={formData.email}
            onChange={handleChange}
            required
          />

          {errors.email && (
            <span className="field-error">
              {errors.email}
            </span>
          )}
        </div>
      </div>

      <div className="form-row" style={{ display: "block" }}>
        <div className="form-group" style={{ width: "100%", maxWidth: "none" }}>
          <label htmlFor="password">
            Password*
          </label>

          <div className="input-password-wrapper">
            <input
              type={showPassword ? 'text' : 'password'}
              id="password"
              name="password"
              placeholder="Create a password"
              autoComplete="new-password"
              value={formData.password}
              onChange={handleChange}
              required
              minLength={8}
            />

            <button
              type="button"
              className="input-password-toggle"
              onClick={() => setShowPassword(!showPassword)}
              aria-label={showPassword ? "Hide password" : "Show password"}
            >
              <svg
                viewBox="0 0 24 24"
                fill="none"
                stroke="currentColor"
                strokeWidth="2"
                width="18"
                height="18"
              >
                {showPassword ? (
                  <>
                    <path d="M17.94 17.94A10.07 10.07 0 0112 20c-7 0-11-8-11-8a18.45 18.45 0 015.06-5.94" />
                    <path d="M9.9 4.24A9.12 9.12 0 0112 4c7 0 11 8 11 8a18.5 18.5 0 01-2.16 3.19" />
                    <line x1="1" y1="1" x2="23" y2="23" />
                  </>
                ) : (
                  <>
                    <path d="M1 12s4-8 11-8 11 8 11 8-4 8-11 8-11-8-11-8z" />
                    <circle cx="12" cy="12" r="3" />
                  </>
                )}
              </svg>
            </button>
          </div>

          {errors.password && (
            <span className="field-error">
              {errors.password}
            </span>
          )}
        </div>

      </div>

      <button type="button" className="btn-link" aria-expanded={showReferral} onClick={() => setShowReferral(!showReferral)}>
        {showReferral ? "Hide referral code" : "Have a referral code?"}
      </button>
      {showReferral && <div className="form-row" style={{ display: "block" }}>
        <div className="form-group" style={{ width: "100%", maxWidth: "none" }}>
          <label htmlFor="referral_code">
            Referral Code (optional)
          </label>

          <input
            type="text"
            id="referral_code"
            name="referral_code"
            placeholder="Enter referral code"
            value={formData.referral_code}
            onChange={handleChange}
            maxLength={8}
            style={{
              textTransform: 'uppercase',
              letterSpacing: '0.1em',
            }}
          />
        </div>
      </div>}

      <button
        type="submit"
        className="btn btn-primary btn-full"
        disabled={isLoading}
      >
        {isLoading ? 'Creating your account...' : 'Create Your Free Account'}
      </button>

      <p className="auth-link">
        Already have an account?{' '}
        <Link to="/login">
          Sign In
        </Link>
      </p>
    </form>
  );
}

export default RegisterForm;
