const BREED_IMAGES = {
  beagle: '/Images/dog_breeds/beagle.jpeg',
  bernese_mountain_dog: '/Images/dog_breeds/bernese_mountain_dog.jpg',
  border_collie: '/Images/dog_breeds/border_collie.jpeg',
  boxer: '/Images/dog_breeds/boxer.jpg',
  cavalier_king_charles: '/Images/dog_breeds/cavalier_king_charles.jpg',
  dachshund: '/Images/dog_breeds/dachshund.jpg',
  dalmatian: '/Images/dog_breeds/dalmatian.jpg',
  doberman_pinscher: '/Images/dog_breeds/doberman_pinscher.jpg',
  french_bulldog: '/Images/dog_breeds/french_bulldog.jpg',
  german_shepherd: '/Images/dog_breeds/german_shepherd.jpg',
  golden_retriever: '/Images/dog_breeds/golden_retriever.jpg',
  great_dane: '/Images/dog_breeds/great_dane.jpg',
  labrador_retriever: '/Images/dog_breeds/labrador_retriever.jpg',
  pitbull: '/Images/dog_breeds/pitbull.jpeg',
  pomeranian: '/Images/dog_breeds/pomeranian.jpg',
  poodle: '/Images/dog_breeds/poodle.png',
  pug: '/Images/dog_breeds/pug.jpg',
  rottweiler: '/Images/dog_breeds/rottweiler.jpg',
  shih_tzu: '/Images/dog_breeds/shih_tzu.jpg',
  siberian_husky: '/Images/dog_breeds/siberian_husky.jpg',
  yorkshire_terrier: '/Images/dog_breeds/yorkshire_terrier.jpg',
};

export const DEFAULT_DOG_IMAGE = '/Images/default-dog-avatar.svg';

const LABEL_OVERRIDES = { cavalier_king_charles: 'Cavalier King Charles Spaniel', pitbull: 'Pitbull', shih_tzu: 'Shih Tzu' };

export const BREED_SUGGESTIONS = [
  ...Object.keys(BREED_IMAGES).map(key => LABEL_OVERRIDES[key] || key.split('_').map(word => word[0].toUpperCase() + word.slice(1)).join(' ')),
  'Mixed Breed',
  'Unknown',
].sort((a, b) => a.localeCompare(b));

function normalize(value) {
  return String(value || '').toLowerCase().replace(/[^a-z]/g, '_').replace(/_+/g, '_').replace(/^_|_$/g, '');
}

const ALIASES = {
  pit_bull: 'pitbull',
  american_pit_bull_terrier: 'pitbull',
  american_pitbull_terrier: 'pitbull',
  lab: 'labrador_retriever',
  labrador: 'labrador_retriever',
  yellow_lab: 'labrador_retriever',
  black_lab: 'labrador_retriever',
  chocolate_lab: 'labrador_retriever',
  golden: 'golden_retriever',
  frenchie: 'french_bulldog',
  husky: 'siberian_husky',
  yorkie: 'yorkshire_terrier',
  doberman: 'doberman_pinscher',
  cavalier_king_charles_spaniel: 'cavalier_king_charles',
  toy_poodle: 'poodle',
  miniature_poodle: 'poodle',
  standard_poodle: 'poodle',
};

export function getDogImageUrl(dog) {
  if (dog?.image) return dog.image;
  const key = normalize(dog?.breed);
  const match = Object.hasOwn(ALIASES, key) ? ALIASES[key] : key;
  return Object.hasOwn(BREED_IMAGES, match) ? BREED_IMAGES[match] : DEFAULT_DOG_IMAGE;
}
