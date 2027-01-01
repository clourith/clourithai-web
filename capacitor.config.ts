import type { CapacitorConfig } from '@capacitor/cli';

const config: CapacitorConfig = {
  appId: 'es.clourithai.app',
  appName: 'ClourithAI',
  webDir: 'mobile/www',
  server: {
    // The Android build workflow can override this with CLOURITHAI_APP_URL.
    // Keep the web app remote so login cookies and API calls stay same-origin.
    url: process.env.CLOURITHAI_APP_URL || 'https://v4.clourithai.es',
    cleartext: false
  },
  android: {
    allowMixedContent: false,
    captureInput: true
  }
};

export default config;
