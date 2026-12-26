import { motion } from 'framer-motion';
import { useState, useEffect, useMemo, useCallback } from 'react';
import { getSchedule } from '../../api/vaccines';
import NoncoreSelector from './NoncoreSelector';
import ScheduleCategory from './ScheduleCategory';
import LoadingSpinner from '../common/LoadingSpinner';
import ExportModal from '../export/ExportModal';
import { useAuth } from '../../context/AuthContext';
import { useNavigate } from 'react-router-dom';
import { trackEvent } from '../../utils/analytics';

function ScheduleView({ dogId, dogName, dog, onScheduleLoad, onVaccinationAdded, onExportReady, onScheduleSummary, premiumOffer }) {
  const { isPro, canExportPdf, isPaid } = useAuth();
  const navigate = useNavigate();
  const [schedule, setSchedule] = useState(null);
  const [dogInfo, setDogInfo] = useState(null);
  const [isLoading, setIsLoading] = useState(true);
  const [error, setError] = useState(null);
  const [selectedNoncore, setSelectedNoncore] = useState([]);
  const [isExportModalOpen, setIsExportModalOpen] = useState(false);
  const [hideContraindicated, setHideContraindicated] = useState(false);

  // Auto-select lifestyle vaccines based on dog's environment
  useEffect(() => {
    if (dog) {
      const autoSelected = [];
      // Dogs that go to daycare, boarding, dog parks, or travel need Bordetella and Influenza
      if (dog.env_daycare_boarding || dog.env_dog_parks || dog.env_travel_shows) {
        autoSelected.push('noncore_bord_in'); // Intranasal Bordetella (most common)
        autoSelected.push('noncore_flu');     // Canine Influenza
      }
      // Dogs in tick-endemic areas (woods, tall grass) need Lyme vaccine
      if (dog.env_tick_exposure) {
        autoSelected.push('noncore_lyme');    // Lyme Disease
      }
      if (autoSelected.length > 0) {
        setSelectedNoncore(autoSelected);
      }
    }
  }, [dog]);

  useEffect(() => {
    fetchSchedule();
  }, [dogId, selectedNoncore]);

  async function fetchSchedule() {
    setIsLoading(true);
    try {
      const data = await getSchedule(dogId, selectedNoncore);
      if (!data.schedule) throw new Error('Schedule unavailable');
      setSchedule(data.schedule);
      setDogInfo(data.dog);
      setError(null);
      onScheduleLoad?.(selectedNoncore);
    } catch (err) {
      setError('Failed to load schedule.');
    } finally {
      setIsLoading(false);
    }
  }

  function handleNoncoreChange(vaccineId) {
    setSelectedNoncore((prev) =>
      prev.includes(vaccineId)
        ? prev.filter((id) => id !== vaccineId)
        : [...prev, vaccineId]
    );
  }

  function handleVaccinationAdded() {
    fetchSchedule();
    onVaccinationAdded?.();
  }

  const hasContraindicated = useMemo(() => {
    if (!schedule) return false;
    return [...schedule.overdue, ...schedule.upcoming, ...schedule.future]
      .some(item => item.contraindicated);
  }, [schedule]);

  const filteredSchedule = useMemo(() => {
    if (!schedule || !hideContraindicated) return schedule;
    return {
      overdue: schedule.overdue.filter(item => !item.contraindicated),
      upcoming: schedule.upcoming.filter(item => !item.contraindicated),
      future: schedule.future.filter(item => !item.contraindicated),
    };
  }, [schedule, hideContraindicated]);

  useEffect(() => {
    onScheduleSummary?.(!isLoading && !error && filteredSchedule ? filteredSchedule.overdue.length : null);
  }, [filteredSchedule, isLoading, error, onScheduleSummary]);

  const hasNoVaccines =
    filteredSchedule &&
    filteredSchedule.overdue.length === 0 &&
    filteredSchedule.upcoming.length === 0 &&
    filteredSchedule.future.length === 0;

  const hasVaccines = filteredSchedule && !hasNoVaccines;

  // Expose export trigger to parent
  const openExport = useCallback(() => setIsExportModalOpen(true), []);
  useEffect(() => {
    onExportReady?.(hasVaccines ? openExport : null);
  }, [hasVaccines, openExport, onExportReady]);

  // Find the first category that has a non-contraindicated item for the tour target,
  // since contraindicated items don't have a "Mark as Done" button
  const hasNonContraindicated = (items) => items.some(item => !item.contraindicated);
  const firstNonEmptyCategory = filteredSchedule
    ? filteredSchedule.overdue.length > 0 && hasNonContraindicated(filteredSchedule.overdue) ? 'overdue'
      : filteredSchedule.upcoming.length > 0 && hasNonContraindicated(filteredSchedule.upcoming) ? 'upcoming'
      : filteredSchedule.future.length > 0 && hasNonContraindicated(filteredSchedule.future) ? 'future'
      : null
    : null;

  return (
    <div className="schedule-view">
      <div className="schedule-view__header">
        <h3>Vaccination Schedule</h3>
      </div>

      {!isLoading && !error && schedule && (
        <div className="pvc-schedule-ready" style={{ margin: '0 0 1rem', padding: '1rem', background: '#effaf4', color: '#17643c', border: '1px solid #b8e4cc', borderRadius: '12px' }}>
          <strong>{dogName}'s personalized vaccine schedule is ready!</strong>
          <p style={{ margin: '.4rem 0 0' }}>Review the recommended vaccinations below, add any past vaccination records and confirm timing with your veterinarian.</p>
        </div>
      )}

      {!isLoading && !error && schedule && (
        <p className="pvc-dog-guidance">Past recommended dates are estimates based on the information available. Add previous vaccination records and review them with your veterinarian; missing records do not establish that a vaccine was missed.</p>
      )}

      <ExportModal
        isOpen={isExportModalOpen}
        onClose={() => setIsExportModalOpen(false)}
        schedule={filteredSchedule}
        dogName={dogName}
        dogInfo={dogInfo}
        dogId={dogId}
        selectedNoncore={selectedNoncore}
      />

      <NoncoreSelector
        selected={selectedNoncore}
        onChange={handleNoncoreChange}
        recommendedIds={dog ? [
          ...(dog.env_daycare_boarding || dog.env_dog_parks || dog.env_travel_shows
            ? ['noncore_bord_in', 'noncore_flu']
            : []),
          ...(dog.env_tick_exposure ? ['noncore_lyme'] : [])
        ] : []}
      />

      {dog && (dog.health_vaccine_reaction === 'yes' ||
               dog.health_immune_condition === 'yes' ||
               dog.health_immunosuppressive_meds === 'yes' ||
               dog.health_pregnant_breeding === 'yes' ||
               dog.medical_conditions?.length > 0) && (
        <div className="health-alert-banner">
          <div className="schedule-item-warning schedule-item-warning--caution">
            <p className="schedule-warning-text">
              <strong>Health Screening Alert:</strong> Based on your health screening answers
              {dog.medical_conditions?.length > 0 && ' and reported medical conditions'}
              , some vaccines below have been flagged with warnings or contraindications.
              Look for warning badges on individual vaccines. Always consult your veterinarian
              before making vaccination decisions.
            </p>
          </div>
        </div>
      )}

      {hasContraindicated && (
        <div className="contraindication-filter">
          <label className="contraindication-filter__label">
            <input
              type="checkbox"
              checked={hideContraindicated}
              onChange={(e) => setHideContraindicated(e.target.checked)}
            />
            Hide contraindicated vaccines
          </label>
        </div>
      )}

      {!isLoading && !error && schedule && premiumOffer}

      {isLoading ? (
        <div className="schedule-loading">
          <LoadingSpinner size="small" />
        </div>
      ) : error ? (
        <div className="error-message">{error}</div>
      ) : hasNoVaccines ? (
        <div className="schedule-empty">
          <p>
            {hideContraindicated && schedule && (schedule.overdue.length > 0 || schedule.upcoming.length > 0 || schedule.future.length > 0)
              ? 'All remaining vaccines are contraindicated. Uncheck the filter above to see them.'
              : 'No scheduled doses to display. Confirm vaccination history with your veterinarian.'}
          </p>
        </div>
      ) : (
        <motion.div
          className="schedule-categories"
          initial={{ opacity: 0, y: 10 }}
          animate={{ opacity: 1, y: 0 }}
          transition={{ duration: 0.4 }}
        >
          <ScheduleCategory
            title="Past scheduled dates — review records"
            items={filteredSchedule.overdue}
            type="overdue"
            dogId={dogId}
            dogName={dogName}
            dogInfo={dogInfo}
            onVaccinationAdded={handleVaccinationAdded}
            markFirstAsTourTarget={firstNonEmptyCategory === 'overdue'}
          />
          <ScheduleCategory
            title="Upcoming (Next 30 Days)"
            items={filteredSchedule.upcoming}
            type="upcoming"
            dogId={dogId}
            dogName={dogName}
            dogInfo={dogInfo}
            onVaccinationAdded={handleVaccinationAdded}
            markFirstAsTourTarget={firstNonEmptyCategory === 'upcoming'}
          />
          <ScheduleCategory
            title="Future"
            items={filteredSchedule.future}
            type="future"
            dogId={dogId}
            dogName={dogName}
            dogInfo={dogInfo}
            onVaccinationAdded={handleVaccinationAdded}
            markFirstAsTourTarget={firstNonEmptyCategory === 'future'}
          />
        </motion.div>
      )}

      {!isPaid && !isLoading && !error && schedule && (
        <div style={{ margin: '1rem 0', padding: '1rem', border: '1px solid #c6dfef', borderRadius: '12px' }}>
          <strong>Want help remembering upcoming vaccinations?</strong>
          <p style={{ margin: '.4rem 0 .8rem' }}>Explore automatic reminders and other Pro Care benefits.</p>
          <button type="button" className="btn btn-outline" onClick={() => {
            trackEvent('pro_upgrade_click', { source: 'schedule_reminder_prompt', feature: 'reminders' });
            navigate('/pricing?feature=reminders&source=schedule_reminder_prompt');
          }}>Explore vaccination reminders →</button>
        </div>
      )}

      <div className="important-notice">
        <h4>Important Notice</h4>
        <p>
          Vaccine schedules are generated based on AAHA (American Animal Hospital Association)
          and WSAVA (World Small Animal Veterinary Association) guidelines. This information
          is provided for educational purposes only and does not constitute veterinary advice.
          Always consult with a licensed veterinarian for decisions about your dog's health
          and vaccination schedule.
        </p>
      </div>
    </div>
  );
}

export default ScheduleView;
