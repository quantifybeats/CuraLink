// Sends the login token with every call to our own API, and signs out when it has expired.
const originalFetch = window.fetch.bind(window);

const SESSION_KEYS = [
  'curalink_token', 'curalink_isLoggedIn', 'curalink_sessionType', 'curalink_patientData',
  'curalink_staffData', 'curalink_userRole', 'curalink_currentPage', 'curalink_patientActiveTab',
];

window.fetch = async (input, init = {}) => {
  const url = typeof input === 'string' ? input : input.url;
  if (!url.startsWith('/api/')) return originalFetch(input, init);

  const token = localStorage.getItem('curalink_token');
  const headers = new Headers(init.headers);
  if (token && !headers.get('Authorization')) headers.set('Authorization', `Bearer ${token}`);

  const response = await originalFetch(input, { ...init, headers });
  const signedIn = localStorage.getItem('curalink_isLoggedIn') === 'true';
  if (response.status === 401 && signedIn && !url.startsWith('/api/v1/auth/')) {
    SESSION_KEYS.forEach((key) => localStorage.removeItem(key));
    window.location.reload();
  }
  return response;
};
