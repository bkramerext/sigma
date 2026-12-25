/** Mount real SIGMA settings and real transport. All API requests must be
 * intercepted by the independent browser fixture; never use real credentials. */
import { useState } from 'react';
import { createRoot } from 'react-dom/client';
import { ProviderUiProvider, useProviderUI } from '../src/provider-ui-transport';
import { ModelProviderDialog } from '../src/ProviderUi';

function FixtureDialog() {
  const value = useProviderUI();
  const [open, setOpen] = useState(false);
  return <>
    <button type="button" disabled={!value?.inventory || value.stale}
      onClick={() => setOpen(true)}>Open provider fixture</button>
    {open && value?.inventory && <ModelProviderDialog
      inventory={value.inventory} transport={value.transport}
      runMutation={value.mutate} stale={value.stale} sponsorAllowance="Unlimited"
      onClose={() => setOpen(false)}/>}
  </>;
}
createRoot(document.getElementById('root')!).render(
  <ProviderUiProvider enabled capability={2} sessionGeneration="dual-pmt-browser-fixture"
    legacyRevision="unchanged" connectorAvailable registrationReady>
    <FixtureDialog/>
  </ProviderUiProvider>
);
