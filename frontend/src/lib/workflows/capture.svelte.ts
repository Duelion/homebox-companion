/**
 * CaptureService - Manages image capture state and operations
 *
 * Responsibilities:
 * - Image collection management (add, remove, update, clear)
 * - Additional images per capture (multi-angle shots)
 * - Image options (separateItems, extraInstructions)
 */

import { workflowLogger as log } from '$lib/utils/logger';
import { revokeImageObjectUrls, photoId } from '$lib/services/serialize';
import type { CapturedImage } from '$lib/types';

// =============================================================================
// CAPTURE SERVICE CLASS
// =============================================================================

export class CaptureService {
	/** Captured images ready for analysis */
	images = $state<CapturedImage[]>([]);

	// =========================================================================
	// IMAGE OPERATIONS
	// =========================================================================

	/** Add a captured image */
	addImage(image: CapturedImage): void {
		log.debug(`Adding image: file="${image.file.name}", size=${image.file.size} bytes`);
		this.images = [{ ...image, cardId: image.cardId ?? photoId(image.file) }, ...this.images];
		log.info(`Image added. Total images: ${this.images.length}`);
	}

	/** Remove an image by index */
	removeImage(index: number): void {
		const removedImage = this.images[index];
		if (removedImage) {
			log.debug(`Removing image at index ${index}: file="${removedImage.file.name}"`);
			// Revoke Object URLs to prevent memory leaks
			revokeImageObjectUrls(removedImage);
		}
		this.images = this.images.filter((_, i) => i !== index);
		log.info(`Image removed. Total images: ${this.images.length}`);
	}

	/** Update image options (separateItems, extraInstructions, assetId) */
	updateImageOptions(
		index: number,
		options: Partial<Pick<CapturedImage, 'separateItems' | 'extraInstructions' | 'assetId'>>
	): void {
		log.debug(`Updating options for image ${index}:`, options);
		this.images = this.images.map((img, i) => (i === index ? { ...img, ...options } : img));
	}

	/** Add additional images to a captured image (multi-angle shots) */
	addAdditionalImages(imageIndex: number, files: File[], dataUrls: string[]): void {
		files.forEach((f) => photoId(f));
		log.debug(`Adding ${files.length} additional image(s) to image ${imageIndex}`);
		this.images = this.images.map((img, i) => {
			if (i !== imageIndex) return img;
			const newAdditionalCount = (img.additionalFiles?.length ?? 0) + files.length;
			log.info(`Image ${imageIndex} now has ${newAdditionalCount} additional image(s)`);
			return {
				...img,
				additionalFiles: [...(img.additionalFiles || []), ...files],
				additionalDataUrls: [...(img.additionalDataUrls || []), ...dataUrls],
			};
		});
	}

	/** Remove an additional image from a captured image */
	removeAdditionalImage(imageIndex: number, additionalIndex: number): void {
		log.debug(`Removing additional image ${additionalIndex} from image ${imageIndex}`);

		// Revoke Object URL for the removed additional image to prevent memory leak
		const img = this.images[imageIndex];
		if (img?.additionalDataUrls?.[additionalIndex]?.startsWith('blob:')) {
			URL.revokeObjectURL(img.additionalDataUrls[additionalIndex]);
		}

		this.images = this.images.map((img, i) => {
			if (i !== imageIndex) return img;
			return {
				...img,
				additionalFiles: img.additionalFiles?.filter((_, j) => j !== additionalIndex),
				additionalDataUrls: img.additionalDataUrls?.filter((_, j) => j !== additionalIndex),
			};
		});
	}

	/** Keep the same card and promote its next view. */
	promoteNextPhoto(index: number): void {
		this.images = this.images.map((img, i) => {
			const file = img.additionalFiles?.[0],
				dataUrl = img.additionalDataUrls?.[0];
			if (i !== index || !file || !dataUrl) return img;
			return {
				...img,
				file,
				dataUrl,
				additionalFiles: img.additionalFiles?.slice(1),
				additionalDataUrls: img.additionalDataUrls?.slice(1),
			};
		});
	}
	/** One work unit per source photo in separate mode. Keep the original card ID for regrouping. */
	prepareAnalysis(): void {
		this.images = this.images.flatMap((img) => {
			if (!img.separateItems) return [img];
			return [img.file, ...(img.additionalFiles ?? [])].map((file, i) => ({
				...img,
				file,
				dataUrl: i === 0 ? img.dataUrl : img.additionalDataUrls![i - 1],
				// Keep card metadata for regrouping. Analysis excludes the ID from separate results.
				additionalFiles: [],
				additionalDataUrls: [],
			}));
		});
	}
	restoreCards(): void {
		const cards: CapturedImage[] = [];
		for (const image of this.images) {
			const last = cards.at(-1);
			if (last && image.cardId && last.cardId === image.cardId) {
				last.additionalFiles = [
					...(last.additionalFiles ?? []),
					image.file,
					...(image.additionalFiles ?? []),
				];
				last.additionalDataUrls = [
					...(last.additionalDataUrls ?? []),
					image.dataUrl,
					...(image.additionalDataUrls ?? []),
				];
			} else cards.push({ ...image });
		}
		this.images = cards;
	}
	/** Clear all captured images */
	clear(): void {
		log.debug(`Clearing all images (was: ${this.images.length})`);
		// Revoke all Object URLs to prevent memory leaks
		for (const image of this.images) {
			revokeImageObjectUrls(image);
		}
		this.images = [];
	}

	// =========================================================================
	// GETTERS
	// =========================================================================

	/** Check if there are any captured images */
	get hasImages(): boolean {
		return this.images.length > 0;
	}

	/** Get the count of captured images */
	get count(): number {
		return this.images.length;
	}

	/** Get an image by index */
	getImage(index: number): CapturedImage | null {
		return this.images[index] ?? null;
	}
}
