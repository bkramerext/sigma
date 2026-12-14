/** Test-only mounting page for the actual saved-session reader. */
import { createRoot } from 'react-dom/client';
import SessionLogPage from '../src/SessionLogPage';

createRoot(document.getElementById('root')!).render(
  <main className="workspace-page session-workspace"><SessionLogPage/></main>
);
