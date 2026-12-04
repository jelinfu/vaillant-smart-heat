import React from 'react';
import ReactDOM from 'react-dom/client';
import App from './App';
import './index.css';

const isStandalonePwa =
  window.matchMedia?.('(display-mode: standalone)').matches ||
  Boolean((window.navigator as Navigator & { standalone?: boolean }).standalone);

if (isStandalonePwa) {
  document.documentElement.classList.add('pwa-standalone');
}

ReactDOM.createRoot(document.getElementById('root')!).render(
  <React.StrictMode>
    <App />
  </React.StrictMode>
);
