/**
 * Serialization utilities for session persistence
 *
 * Handles conversion between runtime types (with File objects and Object URLs)
 * and storable types (with base64 data URLs only).
 *
 * Persistence format:
 * - This format represents images as base64 data URLs rather than File objects
 * - Object URLs (blob:...) are session-scoped and become invalid after page reload
 * - Base64 data URLs preserve image bytes across reloads
 */
import { workflowLogger } from '#lib/utils/logger';
import { createUuidV4 } from '#lib/utils/uuid';

import type {
	CapturedImage,
	ReviewItem,
	ConfirmedItem,
	ScanStatus,
	ThumbnailTransform,
	ItemCore,
	ItemExtended,
	ImageAnalysisStatus,
	ItemSubmissionStatus,
	DuplicateMatch,
} from '#lib/types';

// =============================================================================
// STORED TYPES (Serializable - no File objects or Object URLs)
// =============================================================================

const photoIds = new WeakMap<File, string>();
export function photoId(file: File, stored?: string): string {
	const id = stored ?? photoIds.get(file) ?? createUuidV4();
	photoIds.set(file, id);
	return id;
}

/** Serializable version of CapturedImage */
export interface StoredImage {
	cardId?: string;
	additionalIds?: string[];
	id: string;
	filename: string;
	mimeType: string;
	/** base64 data URL (NOT object URL) */
	dataUrl: string;
	separateItems: boolean;
	extraInstructions: string;
	/** base64 data URLs for additional images */
	additionalDataUrls?: string[];
	additionalFilenames?: string[];
	additionalMimeTypes?: string[];
	/** Custom asset ID from pre-printed QR codes */
	assetId?: string | null;
}

/** Serializable version of ReviewItem */
export interface StoredReviewItem extends ItemCore, ItemExtended {
	sourceCardId?: string;
	reviewId?: string;
	/** Ordered selected photos; absent on older sessions. Empty means explicitly removed. */
	photos?: ReviewPhoto[];
	custom_fields?: Record<string, string> | null;
	sourceImageIndex: number;
	/** Original image filename for reconstruction */
	originalFilename?: string;
	originalMimeType?: string;
	customThumbnail?: string;
	thumbnailTransform?: ThumbnailTransform;
	/** Already base64 from backend */
	compressedDataUrl?: string;
	compressedAdditionalDataUrls?: string[];
	/** Duplicate match info if serial matches an existing item */
	duplicate_match?: DuplicateMatch | null;
}

// Original captures already store the bytes. Review-only additions remain self-contained.
type ReviewPhoto = StoredPhoto | { captureId: string };
export interface StoredPhoto {
	id?: string;
	dataUrl: string;
	filename: string;
	mimeType: string;
}

/** Serializable version of ConfirmedItem */
export interface StoredConfirmedItem extends StoredReviewItem {
	confirmed: true;
}

/** Complete session state for IndexedDB storage */
export interface StoredSession {
	// Metadata
	id: string;
	createdAt: number;
	updatedAt: number;
	status: ScanStatus;

	// Location context
	locationId: string | null;
	locationName: string | null;
	locationPath: string | null;
	parentItemId: string | null;
	parentItemName: string | null;

	// Images (fully serializable)
	images: StoredImage[];

	// Review state (fully serializable)
	detectedItems: StoredReviewItem[];
	confirmedItems: StoredConfirmedItem[];
	currentReviewIndex: number;
	/** Unconfirmed edits, separate from canonical detections and confirmed rows. */
	activeReviewDraft?: StoredReviewItem;

	// Analysis state (for partial_analysis recovery)
	imageStatuses?: Record<number, ImageAnalysisStatus>;
	// Optional for compatibility with drafts saved before submission recovery.
	submission?: {
		submissionIds?: Record<number, string>;
		itemStatuses: Record<number, ItemSubmissionStatus>;
		createdItemIds: Record<number, string>;
		lastErrors: string[];
		rowWarnings?: Record<number, string>;
	};
}

// =============================================================================
// FILE CONVERSION UTILITIES
// =============================================================================

/**
 * Convert a File to a base64 data URL.
 * This is the key operation for making Files serializable.
 */
const fileDataCache = new WeakMap<File, Promise<string>>();

export function fileToDataUrl(file: File): Promise<string> {
	const cached = fileDataCache.get(file);
	if (cached) return cached;
	const reading = new Promise<string>((resolve, reject) => {
		const reader = new FileReader();
		reader.onload = () => {
			if (typeof reader.result === 'string') {
				resolve(reader.result);
			} else {
				reject(new Error('FileReader did not return a string'));
			}
		};
		reader.onerror = () => reject(reader.error);
		reader.readAsDataURL(file);
	});
	fileDataCache.set(file, reading);
	void reading.catch(() => fileDataCache.delete(file));
	return reading;
}

/** Files are immutable; serialize bytes once even across metadata autosaves. */
export async function serializeReviewPhotos(
	item: ReviewItem,
	captured?: ReadonlySet<File>
): Promise<ReviewPhoto[]> {
	const files = [
		...(item.originalFile ? [item.originalFile] : []),
		...(item.additionalImages ?? []),
	];
	return Promise.all(
		files.map(async (file) =>
			captured?.has(file)
				? { captureId: photoId(file) }
				: {
						id: photoId(file),
						dataUrl: await fileToDataUrl(file),
						filename: file.name,
						mimeType: file.type,
					}
		)
	);
}

/**
 * Convert a base64 data URL back to a File object.
 * This reverses the fileToDataUrl operation.
 */
export async function dataUrlToFile(
	dataUrl: string,
	filename: string,
	mimeType?: string
): Promise<File> {
	// Extract mime type from data URL if not provided
	const mimeMatch = dataUrl.match(/^data:([^;]+);/);
	const actualMimeType = mimeType || mimeMatch?.[1] || 'image/jpeg';

	// Log warning if we had to fall back to default MIME type
	if (!mimeType && !mimeMatch?.[1]) {
		workflowLogger.warn(
			'[serialize] Could not extract MIME type from data URL, falling back to image/jpeg'
		);
	}

	// Fetch the data URL to get a blob
	const response = await fetch(dataUrl);
	const blob = await response.blob();

	return new File([blob], filename, { type: actualMimeType });
}

// =============================================================================
// OBJECT URL CLEANUP
// =============================================================================

/**
 * Revoke Object URLs associated with a CapturedImage to prevent memory leaks.
 *
 * Object URLs (blob:...) are created during deserialization for efficient display.
 * They must be revoked when the image is no longer needed (e.g., workflow reset,
 * image removal, or before page unload).
 *
 * @param image - The CapturedImage whose Object URLs should be revoked
 */
export function revokeImageObjectUrls(image: CapturedImage): void {
	// Revoke main image Object URL
	// Only revoke if it's an Object URL (starts with 'blob:')
	if (image.dataUrl?.startsWith('blob:')) {
		URL.revokeObjectURL(image.dataUrl);
	}

	// Revoke additional image Object URLs
	if (image.additionalDataUrls) {
		for (const url of image.additionalDataUrls) {
			if (url?.startsWith('blob:')) {
				URL.revokeObjectURL(url);
			}
		}
	}
}

// =============================================================================
// SERIALIZATION (Runtime → Stored)
// =============================================================================

/**
 * Serialize a CapturedImage to StoredImage.
 * Converts File objects and Object URLs to base64 data URLs.
 */
export async function serializeImage(img: CapturedImage): Promise<StoredImage> {
	// Convert main file to base64
	const dataUrl = await fileToDataUrl(img.file);

	// Convert additional files to base64
	let additionalDataUrls: string[] | undefined;
	let additionalFilenames: string[] | undefined;
	let additionalMimeTypes: string[] | undefined;

	if (img.additionalFiles && img.additionalFiles.length > 0) {
		additionalDataUrls = await Promise.all(img.additionalFiles.map(fileToDataUrl));
		additionalFilenames = img.additionalFiles.map((f) => f.name);
		additionalMimeTypes = img.additionalFiles.map((f) => f.type || 'image/jpeg');
	}

	return {
		id: photoId(img.file),
		cardId: img.cardId,
		additionalIds: img.additionalFiles?.map((f) => photoId(f)),
		filename: img.file.name,
		mimeType: img.file.type || 'image/jpeg',
		dataUrl,
		separateItems: img.separateItems,
		extraInstructions: img.extraInstructions,
		additionalDataUrls,
		additionalFilenames,
		additionalMimeTypes,
		assetId: img.assetId,
	};
}

/**
 * Serialize a ReviewItem to StoredReviewItem.
 * The scan serializer saves selected files separately.
 */
export function serializeReviewItem(item: ReviewItem): StoredReviewItem {
	return {
		reviewId: item.reviewId,
		// ItemCore fields
		name: item.name,
		quantity: item.quantity,
		description: item.description,
		tag_ids: item.tag_ids,
		// ItemExtended fields
		manufacturer: item.manufacturer,
		model_number: item.model_number,
		serial_number: item.serial_number,
		purchase_price: item.purchase_price,
		purchase_from: item.purchase_from,
		notes: item.notes,
		asset_id: item.asset_id,
		custom_fields: item.custom_fields,
		// ReviewItem-specific fields
		sourceCardId: item.sourceCardId,
		sourceImageIndex: item.sourceImageIndex,
		originalFilename: item.originalFile?.name,
		originalMimeType: item.originalFile?.type,
		customThumbnail: item.customThumbnail,
		thumbnailTransform: item.thumbnailTransform,
		compressedDataUrl: item.compressedDataUrl,
		compressedAdditionalDataUrls: item.compressedAdditionalDataUrls,
		duplicate_match: item.duplicate_match,
	};
}

/**
 * Serialize a ConfirmedItem to StoredConfirmedItem.
 */
export function serializeConfirmedItem(item: ConfirmedItem): StoredConfirmedItem {
	return {
		...serializeReviewItem(item),
		confirmed: true,
	};
}

// =============================================================================
// DESERIALIZATION (Stored → Runtime)
// =============================================================================

/**
 * Deserialize a StoredImage back to CapturedImage.
 * Converts base64 data URLs back to File objects and creates fresh Object URLs.
 */
export async function deserializeImage(stored: StoredImage): Promise<CapturedImage> {
	// Convert base64 back to File
	const file = await dataUrlToFile(stored.dataUrl, stored.filename, stored.mimeType);

	// Convert additional images
	let additionalFiles: File[] | undefined;
	let additionalDataUrls: string[] | undefined;

	if (stored.additionalDataUrls && stored.additionalDataUrls.length > 0) {
		additionalFiles = await Promise.all(
			stored.additionalDataUrls.map((url, i) => {
				const filename = stored.additionalFilenames?.[i] || `additional_${i}.jpg`;
				const mimeType = stored.additionalMimeTypes?.[i]; // Let dataUrlToFile extract from URL if missing
				return dataUrlToFile(url, filename, mimeType);
			})
		);
		// Create fresh Object URLs for display
		additionalDataUrls = additionalFiles.map((f) => URL.createObjectURL(f));
	}

	photoId(file, stored.id);
	additionalFiles?.forEach((f, i) => photoId(f, stored.additionalIds?.[i]));
	return {
		cardId: stored.cardId ?? stored.id,
		file,
		// Create fresh Object URL for display (NOT the base64 - Object URLs are more memory efficient for display)
		dataUrl: URL.createObjectURL(file),
		separateItems: stored.separateItems,
		extraInstructions: stored.extraInstructions,
		additionalFiles,
		additionalDataUrls,
		assetId: stored.assetId,
	};
}

/**
 * Deserialize a StoredReviewItem back to ReviewItem.
 * Prefer the explicit photo list, including an intentionally empty selection.
 */
export async function deserializeReviewItem(
	stored: StoredReviewItem,
	captured?: ReadonlyMap<string, File>
): Promise<ReviewItem> {
	let originalFile: File | undefined;
	let additionalImages: File[] | undefined;
	if (stored.photos) {
		const files = await Promise.all(
			stored.photos.map(async (photo) => {
				if ('captureId' in photo) {
					const file = captured?.get(photo.captureId);
					if (!file) throw new Error('Missing captured photo in scan draft');
					return file;
				}
				const file = await dataUrlToFile(photo.dataUrl, photo.filename, photo.mimeType);
				photoId(file, photo.id);
				return file;
			})
		);
		originalFile = files[0];
		additionalImages = files.slice(1);
	} else {
		// Legacy drafts only retained compressed upload data.
		if (stored.compressedDataUrl && stored.originalFilename) {
			originalFile = await dataUrlToFile(
				stored.compressedDataUrl,
				stored.originalFilename,
				stored.originalMimeType
			);
		}
		if (stored.compressedAdditionalDataUrls?.length) {
			additionalImages = await Promise.all(
				stored.compressedAdditionalDataUrls.map((url, i) =>
					dataUrlToFile(url, `additional_${i}.jpg`, 'image/jpeg')
				)
			);
		}
	}

	return {
		reviewId: stored.reviewId,
		// ItemCore fields
		name: stored.name,
		quantity: stored.quantity,
		description: stored.description,
		tag_ids: stored.tag_ids,
		// ItemExtended fields
		manufacturer: stored.manufacturer,
		model_number: stored.model_number,
		serial_number: stored.serial_number,
		purchase_price: stored.purchase_price,
		purchase_from: stored.purchase_from,
		notes: stored.notes,
		asset_id: stored.asset_id,
		custom_fields: stored.custom_fields,
		// ReviewItem-specific fields
		sourceCardId: stored.sourceCardId,
		sourceImageIndex: stored.sourceImageIndex,
		originalFile,
		additionalImages,
		customThumbnail: stored.customThumbnail,
		thumbnailTransform: stored.thumbnailTransform,
		compressedDataUrl: stored.compressedDataUrl,
		compressedAdditionalDataUrls: stored.compressedAdditionalDataUrls,
		duplicate_match: stored.duplicate_match,
	};
}

/**
 * Deserialize a StoredConfirmedItem back to ConfirmedItem.
 */
export async function deserializeConfirmedItem(
	stored: StoredConfirmedItem,
	captured?: ReadonlyMap<string, File>
): Promise<ConfirmedItem> {
	const reviewItem = await deserializeReviewItem(stored, captured);
	return {
		...reviewItem,
		confirmed: true,
	};
}
