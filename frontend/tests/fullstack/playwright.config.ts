import { defineConfig } from '@playwright/test';

if (!process.env.HBC_SMOKE_URL) {
	throw new Error(
		'Run this smoke test through tests/test_fullstack_smoke.py; see tests/README.md.'
	);
}

const liveAI = process.env.HBC_LIVE_AI_CHAT === '1';
export default defineConfig({
	testDir: '.',
	testMatch: liveAI
		? 'live-ai.spec.ts'
		: ['scan.spec.ts', 'chat.spec.ts', 'routing.spec.ts', 'advanced.spec.ts'],
	workers: 1,
	retries: 0,
	forbidOnly: true,
	timeout: 60_000,
	outputDir: liveAI ? '../../test-results/live-ai' : '../../test-results/fullstack',
	reporter: 'list',
	use: {
		baseURL: process.env.HBC_SMOKE_URL,
		browserName: 'chromium',
		actionTimeout: 12_000,
		serviceWorkers: 'block',
		trace: liveAI ? 'off' : 'retain-on-failure',
		screenshot: 'only-on-failure',
	},
});
