import assert from 'node:assert/strict';
import { copyFileSync, existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, symlinkSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import test from 'node:test';
import { fileURLToPath, pathToFileURL } from 'node:url';

test('Vite retires the generated old Home background and preserves live artwork', async () => {
  const root = mkdtempSync(join(tmpdir(), 'sigma-artwork-'));
  const frontend = join(root, 'frontend');
  const assets = join(root, 'assets');
  const publicDir = join(frontend, 'public');
  const source = fileURLToPath(new URL('../', import.meta.url));
  try {
    mkdirSync(assets);
    mkdirSync(publicDir, { recursive: true });
    copyFileSync(join(source, 'vite.config.ts'), join(frontend, 'vite.config.ts'));
    copyFileSync(join(source, 'package.json'), join(frontend, 'package.json'));
    copyFileSync(join(source, '..', 'pyproject.toml'), join(root, 'pyproject.toml'));
    symlinkSync(join(source, 'node_modules'), join(frontend, 'node_modules'), 'dir');
    const copied = [
      'sigma-home-background-copper.png',
      'sigma-slogan-copper-approved.png',
      'sigma-workspace-logo.png',
    ];
    const retained = ['sigma-project-header.png', 'sigma-atmosphere.svg', 'favicon.svg'];
    for (const name of copied) {
      copyFileSync(join(source, '..', 'assets', name), join(assets, name));
    }
    for (const name of retained) {
      copyFileSync(join(source, 'public', name), join(publicDir, name));
    }
    const obsolete = join(publicDir, 'sigma-home-background.png');
    assert.equal(existsSync(join(source, '..', 'assets', 'sigma-home-background.png')), false);
    assert.equal(existsSync(join(source, 'public', 'custom-project-type-hexagon.svg')), false);

    // Simulate a reused checkout and then a clean subsequent configuration load.
    writeFileSync(obsolete, 'stale old generated artwork');
    const configUrl = pathToFileURL(join(frontend, 'vite.config.ts')).href;
    await import(configUrl);
    assert.equal(existsSync(obsolete), false);
    for (const name of copied) {
      assert.deepEqual(readFileSync(join(publicDir, name)), readFileSync(join(assets, name)));
      rmSync(join(publicDir, name));
    }
    await import(configUrl + '?clean');
    assert.equal(existsSync(obsolete), false);
    for (const name of copied) {
      assert.deepEqual(readFileSync(join(publicDir, name)), readFileSync(join(assets, name)));
    }
    for (const name of retained) {
      assert.deepEqual(readFileSync(join(publicDir, name)), readFileSync(join(source, 'public', name)));
    }
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});
