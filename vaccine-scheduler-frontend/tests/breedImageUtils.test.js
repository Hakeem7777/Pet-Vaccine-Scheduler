import test from 'node:test';
import assert from 'node:assert/strict';
import { getDogImageUrl, DEFAULT_DOG_IMAGE, BREED_SUGGESTIONS } from '../src/utils/breedImageUtils.js';

test('uploaded photos take priority', () => {
  assert.equal(getDogImageUrl({ image: '/custom.png', breed: 'Beagle' }), '/custom.png');
});
test('recognized breed and aliases use existing image', () => {
  assert.equal(getDogImageUrl({ breed: 'Golden Retriever' }), '/Images/dog_breeds/golden_retriever.jpg');
  assert.equal(getDogImageUrl({ breed: 'Lab' }), '/Images/dog_breeds/labrador_retriever.jpg');
  assert.equal(getDogImageUrl({ breed: 'Pit Bull' }), '/Images/dog_breeds/pitbull.jpeg');
});
test('unknown, mixed, blank and unsupported breed use neutral avatar', () => {
  for (const breed of ['', 'Unknown', 'Mixed Breed', 'Akita', undefined, 'constructor']) {
    assert.equal(getDogImageUrl({ breed }), DEFAULT_DOG_IMAGE);
  }
});
test('suggestions include supported breeds and unknown', () => {
  assert.ok(BREED_SUGGESTIONS.includes('Golden Retriever'));
  assert.ok(BREED_SUGGESTIONS.includes('Unknown'));
});
