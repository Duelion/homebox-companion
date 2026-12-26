import assert from 'node:assert/strict';
import test from 'node:test';
import { prepareReviewItem } from '../../src/lib/workflows/prepare-review-item.ts';

function file(name, contents = name) {
	return new File([contents], name, { type: 'image/jpeg' });
}

function reviewItem(originalFile, additionalImages = []) {
	return {
		name: 'Desk lamp',
		quantity: 1,
		description: 'Brass desk lamp',
		sourceImageIndex: 2,
		originalFile,
		additionalImages,
		compressedDataUrl: 'data:image/jpeg;base64,cHJpbWFyeQ==',
		compressedAdditionalDataUrls: ['data:image/jpeg;base64,YWRkaXRpb25hbA=='],
		customThumbnail: 'data:image/jpeg;base64,dGh1bWJuYWls',
		thumbnailTransform: {
			scale: 1.2,
			rotation: 90,
			offsetX: 4,
			offsetY: -3,
			sourceImageIndex: 1,
			dataUrl: 'data:image/jpeg;base64,dHJhbnNmb3Jt',
		},
		manufacturer: 'Acme',
		model_number: 'DL-2',
		serial_number: 'A-12',
		purchase_price: 20,
		purchase_from: 'Store',
		notes: 'Keep upright',
		asset_id: '000-042',
		custom_fields: { Warranty: 'Two years' },
	};
}

test('unchanged views preserve cached uploads, thumbnail and edited fields', () => {
	const views = [file('primary.jpg'), file('detail.jpg')];
	const item = reviewItem(views[0], views.slice(1));
	assert.deepEqual(prepareReviewItem(item, [...views], views), item);
});

test('edits invalidate cached uploads and preserve the selected photo order', () => {
	const primary = file('primary.jpg');
	const a = file('angle.jpg');
	const b = file('angle.jpg', 'another view');
	const original = Object.freeze([primary, a, b]);
	const item = Object.freeze(reviewItem(primary, Object.freeze([a, b])));
	for (const edited of [
		[primary, a, b, file('added.jpg')],
		[primary, b],
		[primary, a, file('angle.jpg', 'replacement')],
		[file('primary.jpg', 'replacement'), a, b],
		[primary, b, a],
		[],
	]) {
		const result = prepareReviewItem(item, Object.freeze(edited), original);
		assert.equal(result.compressedDataUrl, undefined);
		assert.equal(result.compressedAdditionalDataUrls, undefined);
		assert.equal(result.originalFile, edited[0]);
		assert.deepEqual(result.additionalImages, edited.slice(1));
		// Same-name photos must keep their identity even when their metadata matches.
		result.additionalImages.forEach((view, i) => assert.equal(view, edited[i + 1]));
		assert.equal(result.customThumbnail, edited.length ? item.customThumbnail : undefined);
		assert.deepEqual(result.thumbnailTransform, item.thumbnailTransform);
		assert.equal(result.manufacturer, item.manufacturer);
		assert.deepEqual(result.custom_fields, item.custom_fields);
	}
});
