import { trackEvent } from '../../utils/analytics';
import { useEffect, useState } from 'react';
import { createPortal } from 'react-dom';
import { useNavigate } from 'react-router-dom';
import './FirstDogSuccess.css';

export default function FirstDogSuccess({ dog, onDismiss }) {
  const navigate = useNavigate();
  const [confetti, setConfetti] = useState(true);
  useEffect(() => {
    const timer = setTimeout(() => setConfetti(false), 3400);
    return () => clearTimeout(timer);
  }, []);

  function viewSchedule() {
    trackEvent('view_schedule_clicked', { source: 'first_dog_success' });
    navigate('/dogs/' + dog.id);
  }

  return (
    <section className="pvc-first-dog-success" aria-label="Dog profile completed">
      {confetti && createPortal(<div aria-hidden="true" className="pvc-confetti">
        {Array.from({ length: 80 }, (_, i) => <span key={i} style={{
          left: ((i * 37) % 100) + '%',
          backgroundColor: ['#006e96', '#ff7417', '#27ad75', '#e9b321', '#8b5cf6', '#e94b79'][i % 6],
          animationDelay: ((i % 11) * 30) + 'ms',
          '--pvc-drift': ((i % 5) * 16 - 32) + 'px',
        }} />)}
      </div>, document.body)}
      <div role="status">
        <h2>Great job! {dog.name}'s profile is ready!</h2>
        <p>Your next step is to explore {dog.name}'s personalized vaccination schedule and review upcoming vaccinations with your veterinarian.</p>
      </div>
      <div className="pvc-first-dog-success__actions">
        <button type="button" className="btn btn-primary" onClick={viewSchedule}>View {dog.name}'s Vaccine Schedule →</button>
        <button type="button" className="btn btn-outline btn-sm" onClick={onDismiss}>Dismiss</button>
      </div>
    </section>
  );
}
