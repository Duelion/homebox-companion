import assert from 'node:assert/strict';
import test from 'node:test';
import { readFileSync } from 'node:fs';
import { CANVAS_COLORS } from '../../src/lib/utils/canvas-colors.ts';

test('canvas colors and overlays follow the CSS palette', () => {
	const css = readFileSync(new URL('../../src/app.css', import.meta.url), 'utf8');
	function token(name) {
		const value = css.match(new RegExp(`--color-${name}:\\s*(#[0-9a-f]{6});`, 'i'))?.[1];
		assert.ok(value, `Missing CSS color token ${name}`);
		return value;
	}
	function alpha(hex, opacity) {
		const channels = hex
			.slice(1)
			.match(/../g)
			.map((channel) => parseInt(channel, 16));
		return `rgba(${channels.join(', ')}, ${opacity})`;
	}
	const background = token('neutral-950');
	const primary = token('primary-500');
	assert.equal(CANVAS_COLORS.background, background);
	assert.equal(CANVAS_COLORS.primary, primary);
	assert.equal(CANVAS_COLORS.primaryOverlay, alpha(primary, 0.8));
	assert.equal(CANVAS_COLORS.dimOverlay, alpha(background, 0.6));
});
