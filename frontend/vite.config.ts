import { copyFileSync, readFileSync, rmSync } from 'node:fs';
import { execFileSync } from 'node:child_process';
import { defineConfig } from 'vite';

function buildCommit(): string {
  const supplied = process.env.SIGMA_BUILD_COMMIT ?? process.env.GITHUB_SHA;
  if (supplied) return supplied.slice(0, 7);
  try { return execFileSync('git', ['rev-parse', '--short=7', 'HEAD'], { encoding: 'utf8' }).trim(); }
  catch { return 'unknown'; }
}

// Python project metadata is the canonical product version.
function productVersion(): string {
  const metadata = readFileSync(new URL('../pyproject.toml', import.meta.url), 'utf8');
  const section = metadata.split(/^\[project\]\s*$/m)[1]?.split(/^\[/m)[0];
  const version = section?.match(/^version\s*=\s*"([^"]+)"/m)?.[1];
  if (!version) throw new Error('Missing [project].version in pyproject.toml');
  const frontendVersion = JSON.parse(readFileSync(new URL('./package.json', import.meta.url), 'utf8')).version;
  if (frontendVersion !== version) throw new Error('Frontend and Python product versions differ');
  return version;
}

// Remove the retired generated copy left by older checkouts before Vite scans publicDir.
rmSync(new URL('./public/sigma-home-background.png', import.meta.url), { force: true });

// Copy before Vite scans publicDir. buildStart is too late on a clean dev launch.
for (const name of [
  'sigma-home-background-copper.png',
  'sigma-slogan-copper-approved.png',
  'sigma-workspace-logo.png',
]) {
  copyFileSync(new URL(`../assets/${name}`, import.meta.url), new URL(`./public/${name}`, import.meta.url));
}

export default defineConfig({
  define: { __SIGMA_BUILD_COMMIT__: JSON.stringify(buildCommit()), __SIGMA_VERSION__: JSON.stringify(productVersion()) },
  server: {
    proxy: {
      // Only the opt-in container POC needs an API WebSocket proxy in local Vite.
      // Keep its HTTP assets and RFB WebSocket on the same authenticated origin.
      ...(process.env.SIGMA_PERSONAL_BROWSER_LAB_ENABLED === '1'
        ? { '/api/ai/personal-browser/window': {
            target: process.env.SIGMA_API_TARGET ?? 'http://127.0.0.1:8000',
            ws: true,
          } }
        : {}),
      '/api': process.env.SIGMA_API_TARGET ?? 'http://127.0.0.1:8000',
    },
  },
});
