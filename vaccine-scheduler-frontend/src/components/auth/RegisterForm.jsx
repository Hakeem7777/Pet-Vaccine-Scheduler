import { useEffect, useState } from 'react';
import { Link, useNavigate } from 'react-router-dom';
import { useAuth } from '../../context/AuthContext';

function RegisterForm({ onSuccess }) {
  const { register } = useAuth();
  const navigate = useNavigate();

  const [formData, setFormData] = useState({
    username: '',
    email: '',
    password: '',
    password_confirm: '',
    referral_code: '',
  });

  const [showPassword, setShowPassword] = useState(false);
  const [showConfirmPassword, setShowConfirmPassword] = useState(false);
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
      await register(formData);

      let attribution = {};

      try {
        attribution = JSON.parse(
          localStorage.getItem('pvc_marketing_attribution') || '{}'
        );
      } catch {
        attribution = {};
      }

      if (window.gtag) {
        window.gtag('event', 'registration_submitted', {
          method: 'email',
          source: attribution.utm_source || 'direct',
          medium: attribution.utm_medium || '',
          campaign: attribution.utm_campaign || '',
          content: attribution.utm_content || '',
        });
      }

      localStorage.setItem(
        'pvc_registration_attribution',
        JSON.stringify({
          ...attribution,
          email: formData.email,
          registration_submitted_at: new Date().toISOString(),
        })
      );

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
        Once your account is set up, add your dog to create their vaccine schedule.
      </p>

      {errors.general && (
        <div className="error-message">
          {errors.general}
        </div>
      )}

      <div className="form-row">
        <div className="form-group">
          <label htmlFor="username">
            Username*
          </label>

          <input
            type="text"
            id="username"
            name="username"
            placeholder="Enter your username"
            value={formData.username}
            onChange={handleChange}
            required
          />

          {errors.username && (
            <span className="field-error">
              {errors.username}
            </span>
          )}
        </div>

        <div className="form-group">
          <label htmlFor="email">
            Email*
          </label>

          <input
            type="email"
            id="email"
            name="email"
            placeholder="Enter your email"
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

      <div className="form-row">
        <div className="form-group">
          <label htmlFor="password">
            Password*
          </label>

          <div className="input-password-wrapper">
            <input
              type={showPassword ? 'text' : 'password'}
              id="password"
              name="password"
              placeholder="Enter your password"
              value={formData.password}
              onChange={handleChange}
              required
              minLength={8}
            />

            <button
              type="button"
              className="input-password-toggle"
              onClick={() => setShowPassword(!showPassword)}
              tabIndex={-1}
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

        <div className="form-group">
          <label htmlFor="password_confirm">
            Confirm Password
          </label>

          <div className="input-password-wrapper">
            <input
              type={showConfirmPassword ? 'text' : 'password'}
              id="password_confirm"
              name="password_confirm"
              placeholder="Enter your password"
              value={formData.password_confirm}
              onChange={handleChange}
              required
            />

            <button
              type="button"
              className="input-password-toggle"
              onClick={() =>
                setShowConfirmPassword(!showConfirmPassword)
              }
              tabIndex={-1}
            >
              <svg
                viewBox="0 0 24 24"
                fill="none"
                stroke="currentColor"
                strokeWidth="2"
                width="18"
                height="18"
              >
                {showConfirmPassword ? (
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

          {errors.password_confirm && (
            <span className="field-error">
              {errors.password_confirm}
            </span>
          )}
        </div>
      </div>

      <div className="form-row">
        <div className="form-group">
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
      </div>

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
