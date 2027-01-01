import client from './client';

export async function getDogs() {
  const response = await client.get('/dogs/');
  return response.data;
}

export async function getDog(id) {
  const response = await client.get(`/dogs/${id}/`);
  return response.data;
}

function buildFormData(data) {
  const formData = new FormData();
  Object.entries(data).forEach(([key, value]) => {
    if (value === null || value === undefined) return;
    if (key === 'medical_conditions' || key === 'medications') {
      formData.append(key, JSON.stringify(value));
    } else if (typeof value === 'boolean') {
      formData.append(key, value ? 'true' : 'false');
    } else {
      formData.append(key, value);
    }
  });
  return formData;
}

export async function createDog(data) {
  if (data.image instanceof File) {
    const formData = buildFormData(data);
    const response = await client.post('/dogs/', formData, {
      headers: { 'Content-Type': 'multipart/form-data' },
    });
    return response.data;
  }
  const response = await client.post('/dogs/', data);
  return response.data;
}

export async function updateDog(id, data) {
  if (data.image instanceof File) {
    const formData = buildFormData(data);
    const response = await client.put(`/dogs/${id}/`, formData, {
      headers: { 'Content-Type': 'multipart/form-data' },
    });
    return response.data;
  }
  const response = await client.put(`/dogs/${id}/`, data);
  return response.data;
}

export async function deleteDog(id) {
  await client.delete(`/dogs/${id}/`);
}

export async function extractFromDocument(dogId, file) {
  const formData = new FormData();
  formData.append('document', file);

  const response = await client.post(
    `/dogs/${dogId}/extract-document/`,
    formData,
    {
      headers: {
        'Content-Type': 'multipart/form-data',
      },
    }
  );
  return response.data;
}

export async function applyExtraction(dogId, extractionData) {
  const response = await client.post(
    `/dogs/${dogId}/apply-extraction/`,
    extractionData
  );
  return response.data;
}

export async function extractFromDocumentNew(file) {
  const formData = new FormData();
  formData.append('document', file);

  const response = await client.post(
    '/ai/extract-document-new/',
    formData,
    {
      headers: {
        'Content-Type': 'multipart/form-data',
      },
    }
  );
  return response.data;
}

export async function resolveVaccines(vaccineNames) {
  const response = await client.post('/ai/resolve-vaccines/', {
    vaccine_names: vaccineNames,
  });
  return response.data.results;
}

export async function getDogDocuments(dogId) {
  const response = await client.get(`/dogs/${dogId}/documents/`);
  return response.data;
}

export async function uploadDogDocument(dogId, file) {
  const formData = new FormData();
  formData.append('document', file);
  const response = await client.post(`/dogs/${dogId}/documents/`, formData, {
    headers: { 'Content-Type': 'multipart/form-data' },
  });
  return response.data;
}

export async function getDogDocumentFile(dogId, documentId, signal) {
  const response = await client.get(
    `/dogs/${dogId}/documents/${documentId}/file/`,
    { responseType: 'blob', signal }
  );
  return response.data;
}

export async function downloadAllDocuments(dogId) {
  const response = await client.get(`/dogs/${dogId}/documents/download-all/`, {
    responseType: 'blob',
  });
  return response;
}

export async function deleteDogDocument(dogId, documentId, revertExtraction = false) {
  const params = revertExtraction ? '?revert_extraction=true' : '';
  await client.delete(`/dogs/${dogId}/documents/${documentId}/${params}`);
}

export async function createDogFromExtraction(extractionData, additionalData) {
  // Merge extracted data with user-provided data
  const dogData = {
    ...extractionData.dog_info,
    ...additionalData,
  };

  // Handle lifestyle data
  if (extractionData.lifestyle) {
    Object.assign(dogData, extractionData.lifestyle);
  }

  const response = await client.post('/dogs/', dogData);
  return {
    dog: response.data,
    vaccinations: extractionData.vaccinations || [],
  };
}
