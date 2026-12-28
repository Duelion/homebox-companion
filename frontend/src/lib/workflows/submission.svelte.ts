/**
 * SubmissionService - Handles item submission to Homebox
 *
 * Responsibilities:
 * - Creating items in Homebox
 * - Uploading attachments (images, thumbnails)
 * - Progress tracking
 * - Retry failed items
 * - Submission result tracking
 */

import { itemValidationError } from '#lib/utils/itemValidation';
import { createUuidV4 } from '#lib/utils/uuid';
import { normalizeAssetId } from '#lib/utils/assetId';
import { items as itemsApi } from '#lib/api/index';
import { ApiError } from '#lib/api/client';

import { workflowLogger as log } from '#lib/utils/logger';
import { hasToken } from '#lib/utils/token';
import type {
	ConfirmedItem,
	Progress,
	ItemInput,
	ItemSubmissionStatus,
	SubmissionResult,
} from '#lib/types';

// =============================================================================
// TYPES
// =============================================================================

export interface SubmitResult {
	success: boolean;
	successCount: number;
	partialSuccessCount: number;
	failCount: number;
	sessionExpired: boolean;
	/** Backend error messages for items that failed to create */
	errors: string[];
}

// =============================================================================
// SUBMISSION SERVICE CLASS
// =============================================================================

export class SubmissionService {
	private submissionIds: Record<number, string> = {};
	constructor(private checkpoint: () => Promise<boolean> = async () => true) {}

	/** Progress of current submission operation */
	progress = $state<Progress | null>(null);

	/** Per-item submission status */
	itemStatuses = $state<Record<number, ItemSubmissionStatus>>({});

	/** Result of last successful submission (for success page) */
	lastResult = $state<SubmissionResult | null>(null);

	/** Error messages from the last submission attempt */
	lastErrors = $state<string[]>([]);

	/** Tracks created item IDs (by submission index) for parent picker */
	// eslint-disable-next-line svelte/prefer-svelte-reactivity -- Private non-reactive map, cleared each submission
	private createdItemIds = new Map<number, string>();

	/** Abort controller for cancellable operations */
	private abortController: AbortController | null = null;

	// =========================================================================
	// HELPERS
	// =========================================================================

	/** Convert data URL to File */
	private async dataUrlToFile(dataUrl: string, filename: string): Promise<File> {
		// Validate data URL format
		if (!dataUrl || !dataUrl.startsWith('data:')) {
			log.warn('Invalid data URL');
			throw new Error(`Invalid data URL for ${filename}`);
		}

		const response = await fetch(dataUrl);
		const blob = await response.blob();

		// Validate blob has content
		if (blob.size === 0) {
			log.warn('Empty image');
			throw new Error(`Empty image data for ${filename}`);
		} else if (blob.size < 1000) {
			log.warn(`Small image (${blob.size} bytes)`);
		}

		log.debug(`Converted data URL (${blob.size} bytes)`);
		return new File([blob], filename, { type: blob.type || 'image/jpeg' });
	}

	/**
	 * Upload attachments for a created item.
	 * Returns status indicating what succeeded/failed.
	 */
	private async uploadAttachments(
		itemId: string,
		confirmedItem: ConfirmedItem,
		signal?: AbortSignal
	): Promise<{ primaryFailed: boolean; additionalFailed: boolean; rejected?: boolean }> {
		let additionalFailed = false;
		const data = confirmedItem.customThumbnail || confirmedItem.compressedDataUrl;
		try {
			const primary = data
				? await this.dataUrlToFile(
						data,
						(confirmedItem.customThumbnail ? 'thumbnail_' : '') +
							confirmedItem.name.replace(/\s+/g, '_') +
							'.jpg'
					)
				: confirmedItem.originalFile;
			if (primary) await itemsApi.uploadAttachment(itemId, primary, { signal });
		} catch (error) {
			if (signal?.aborted) throw error;
			// A transport failure may have lost the acknowledgement after upload.
			return {
				primaryFailed: true,
				additionalFailed: false,
				rejected: error instanceof ApiError && [400, 413, 415, 422].includes(error.status),
			};
		}

		const additionalToUpload: File[] = [];
		// Use compressed additional images if available
		if (
			confirmedItem.compressedAdditionalDataUrls &&
			confirmedItem.compressedAdditionalDataUrls.length > 0
		) {
			for (let i = 0; i < confirmedItem.compressedAdditionalDataUrls.length; i++) {
				try {
					const additionalFile = await this.dataUrlToFile(
						confirmedItem.compressedAdditionalDataUrls[i],
						`${confirmedItem.name.replace(/\s+/g, '_')}_${i + 1}.jpg`
					);
					additionalToUpload.push(additionalFile);
				} catch (error) {
					log.error(`Failed to convert compressed additional image ${i}`, error);
					additionalFailed = true;
				}
			}
		} else if (confirmedItem.additionalImages && confirmedItem.additionalImages.length > 0) {
			// Fallback to original additional images
			additionalToUpload.push(...confirmedItem.additionalImages);
		}

		// Upload all additional images
		for (const addImage of additionalToUpload) {
			try {
				await itemsApi.uploadAttachment(itemId, addImage, { signal });
			} catch (error) {
				if (error instanceof Error && error.name === 'AbortError') {
					throw error;
				}
				log.error(`Failed to upload additional image`, error);
				additionalFailed = true;
			}
		}

		return { primaryFailed: false, additionalFailed };
	}

	/** Submit a single item. Updates itemStatuses. Returns status, optional error, and created ID. */
	private async submitItem(
		index: number,
		confirmedItem: ConfirmedItem,
		locationId: string | null,
		parentId: string | null,
		lookup: boolean,
		signal?: AbortSignal
	): Promise<{ status: ItemSubmissionStatus; error?: string; createdId?: string }> {
		const validationError = itemValidationError(confirmedItem);
		if (validationError) return { status: 'failed', error: validationError };
		if (!lookup) {
			this.submissionIds[index] = createUuidV4();
			this.itemStatuses = { ...this.itemStatuses, [index]: 'creating' };
			if (!(await this.checkpoint())) {
				signal?.throwIfAborted();
				this.itemStatuses = { ...this.itemStatuses, [index]: 'failed' };
				return {
					status: 'failed',
					error: 'Unable to save the scan draft. Free browser storage and retry.',
				};
			}
			signal?.throwIfAborted();
		} else if (!this.submissionIds[index]) return this.unknown(index, confirmedItem.name);

		try {
			const itemInput: ItemInput = {
				name: confirmedItem.name,
				quantity: confirmedItem.quantity,
				description: confirmedItem.description,
				tag_ids: confirmedItem.tag_ids,
				parent_id: parentId,
				manufacturer: confirmedItem.manufacturer,
				model_number: confirmedItem.model_number,
				serial_number: confirmedItem.serial_number,
				purchase_price: confirmedItem.purchase_price,
				purchase_from: confirmedItem.purchase_from,
				notes: confirmedItem.notes,
				custom_fields: confirmedItem.custom_fields,
			};

			const response = await itemsApi.create(
				{
					items: [itemInput],
					submission_id: this.submissionIds[index],
					...(lookup ? { lookup_only: true } : {}),
					location_id: locationId,
				},
				{ signal }
			);

			signal?.throwIfAborted();
			if (
				(response.status === 'outcome_unknown' || response.status === 'in_progress' || lookup) &&
				response.status !== 'rejected'
			) {
				const id = response.created[0]?.id;
				if (!id) return this.unknown(index, confirmedItem.name);
				this.itemStatuses = { ...this.itemStatuses, [index]: 'partial_success' };
				return {
					status: 'partial_success',
					createdId: id,
					error:
						'Creation recorded. Review details and photos in Homebox before making further changes.',
				};
			}
			// Check for backend errors (207 Multi-Status partial failure)
			if (response.errors && response.errors.length > 0) {
				// If we have both created items and errors, it's a partial success
				// For single-item submission, if there's an error, the item failed
				if (response.created.length === 0) {
					const errorMsg = response.errors[0];
					log.error('Backend error creating item');
					this.itemStatuses = { ...this.itemStatuses, [index]: 'failed' };
					return { status: 'failed', error: errorMsg };
				}
				// Creation succeeded, but a later update or cleanup failed. Never
				// upload/delete/recreate this item as if the initial POST had failed.
				this.itemStatuses = { ...this.itemStatuses, [index]: 'partial_success' };
				return {
					status: 'partial_success',
					createdId: response.created[0]?.id,
					error: `Item created, but some details were not saved and photos were not uploaded. Review this item in Homebox. ${response.errors.join('; ')}`,
				};
			}

			if (response.created.length > 0) {
				const createdItem = response.created[0];

				if (createdItem?.id) {
					this.createdItemIds.set(index, createdItem.id);
					this.lastErrors = [
						...this.lastErrors,
						confirmedItem.name + ': Submission interrupted. Check details and photos in Homebox.',
					];
					this.itemStatuses = { ...this.itemStatuses, [index]: 'partial_success' };
					await this.checkpoint();
					signal?.throwIfAborted();
					const uploadResult = await this.uploadAttachments(createdItem.id, confirmedItem, signal);

					// If primary image failed, delete the created item and mark as failed
					if (uploadResult.primaryFailed && uploadResult.rejected) {
						log.warn(`Primary image upload failed, deleting item ${createdItem.id}`);
						try {
							await itemsApi.delete(createdItem.id, signal);
							log.info(`Deleted item ${createdItem.id} after image upload failure`);
						} catch (deleteError) {
							log.error(
								`Failed to cleanup item ${createdItem.id} after upload failure`,
								deleteError
							);
							this.itemStatuses = { ...this.itemStatuses, [index]: 'partial_success' };
							return {
								status: 'partial_success',
								createdId: createdItem.id,
								error:
									'Image upload failed and item deletion could not be confirmed. Review this item in Homebox before creating it again.',
							};
						}
						this.itemStatuses = { ...this.itemStatuses, [index]: 'failed' };
						return {
							status: 'failed',
							error: `Failed to upload image for '${confirmedItem.name}'`,
						};
					}

					const warnings: string[] = [];
					if (uploadResult.primaryFailed)
						warnings.push(
							'Primary photo upload could not be confirmed. Check the item in Homebox.'
						);
					if (uploadResult.additionalFailed)
						warnings.push('Some additional photos could not be confirmed.');
					if (confirmedItem.asset_id) {
						try {
							await itemsApi.update(createdItem.id, { assetId: confirmedItem.asset_id }, signal);
						} catch (error) {
							if (signal?.aborted) throw error;
							warnings.push(`Asset ID '${confirmedItem.asset_id}' could not be confirmed.`);
						}
					}
					if (warnings.length) {
						this.itemStatuses = { ...this.itemStatuses, [index]: 'partial_success' };
						return {
							status: 'partial_success',
							createdId: createdItem.id,
							error: warnings.join(' '),
						};
					}
					// All uploads succeeded
					const status: ItemSubmissionStatus = 'success';
					this.itemStatuses = { ...this.itemStatuses, [index]: status };
					return { status, createdId: createdItem.id };
				}
			}
			return this.unknown(index, confirmedItem.name);
		} catch (error) {
			if (error instanceof Error && error.name === 'AbortError') {
				throw error;
			}
			// Check for 401 authentication error
			if (lookup || (error instanceof ApiError && error.status === 409))
				return this.unknown(index, confirmedItem.name);
			if (error instanceof ApiError && error.status === 401) {
				// Session expired - mark and re-throw
				this.itemStatuses = { ...this.itemStatuses, [index]: 'failed' };
				throw error;
			}
			if (!(error instanceof ApiError) || error.status >= 500 || error.status === 408)
				return this.unknown(index, confirmedItem.name);
			const errorMsg = error.message;
			this.itemStatuses = { ...this.itemStatuses, [index]: 'failed' };
			return { status: 'failed', error: errorMsg };
		}
	}

	// =========================================================================
	private unknown(index: number, name: string) {
		this.itemStatuses = { ...this.itemStatuses, [index]: 'unknown' };
		return {
			status: 'unknown' as const,
			error: `Creation of '${name}' could not be confirmed. Check Homebox before creating it again.`,
		};
	}
	// =========================================================================

	/**
	 * Submit all confirmed items to Homebox.
	 * @param items - Array of confirmed items to submit
	 * @param locationId - Target location ID
	 * @param parentId - Optional parent item ID (for sub-items)
	 * @param options.validateAuth - If true, validate auth token before submitting (default: true)
	 */
	async submitAll(
		items: ConfirmedItem[],
		locationId: string | null,
		parentId: string | null,
		options?: { validateAuth?: boolean }
	): Promise<SubmitResult> {
		return this.submitItems(items, locationId, parentId, 'new', options?.validateAuth !== false);
	}
	private async submitItems(
		items: ConfirmedItem[],
		locationId: string | null,
		parentId: string | null,
		mode: 'new' | 'failed' | 'unknown',
		validateAuth: boolean
	): Promise<SubmitResult> {
		const indices = items
			.map((_, i) => i)
			.filter((i) => (mode === 'new' ? !this.itemStatuses[i] : this.itemStatuses[i] === mode));
		const result: SubmitResult = {
			success: false,
			successCount: 0,
			partialSuccessCount: 0,
			failCount: 0,
			sessionExpired: false,
			errors: [],
		};

		if (!indices.length) {
			result.success = this.allItemsSuccessful();
			return result;
		}
		const error = indices.map((i) => itemValidationError(items[i])).find(Boolean);
		if (error) {
			result.failCount = indices.length;
			result.errors = [error];
			return result;
		}
		if (validateAuth && !hasToken()) {
			result.sessionExpired = true;
			return result;
		}
		this.abortController = new AbortController();
		if (mode === 'new') {
			this.createdItemIds.clear();
			this.itemStatuses = Object.fromEntries(indices.map((i) => [i, 'pending']));
		}
		this.progress = {
			current: 0,
			total: indices.length,
			message: 'Creating items...',
		};

		const signal = this.abortController?.signal;

		try {
			for (const [position, i] of indices.entries()) {
				if (signal?.aborted) {
					return result;
				}

				const itemResult = await this.submitItem(
					i,
					{ ...items[i], asset_id: normalizeAssetId(items[i].asset_id) },
					locationId,
					parentId,
					mode === 'unknown',
					signal
				);

				signal.throwIfAborted();
				if (itemResult.createdId) this.createdItemIds.set(i, itemResult.createdId);
				if (itemResult.status === 'success') {
					result.successCount++;
				} else if (itemResult.status === 'partial_success') {
					result.partialSuccessCount++;
					// Collect warning for partial success (e.g., missing attachments)
					if (itemResult.error) {
						result.errors.push(`${items[i].name}: ${itemResult.error}`);
					}
				} else {
					result.failCount++;
					// Collect error message for failed items
					if (itemResult.error) {
						result.errors.push(itemResult.error);
					} else {
						result.errors.push(`Failed to create '${items[i].name}'`);
					}
				}

				this.lastErrors = [...result.errors];
				// The next row's preflight saves this outcome with its own key.
				this.progress = {
					current: position + 1,
					total: indices.length,
					message: `Created ${result.successCount + result.partialSuccessCount} of ${indices.length}...`,
				};
			}

			result.success = this.allItemsSuccessful();
			// Save errors for UI display
			this.lastErrors = result.errors;
			return result;
		} catch (error) {
			if (
				this.abortController?.signal.aborted ||
				(error instanceof Error && error.name === 'AbortError')
			) {
				this.lastErrors = result.errors;
				return result;
			}
			// Check for 401 authentication error
			if (error instanceof ApiError && error.status === 401) {
				// Include rows that were never attempted when retrying after reauthentication.
				this.itemStatuses = Object.fromEntries(
					Object.entries(this.itemStatuses).map(([index, status]) => [
						index,
						status === 'pending' ? 'failed' : status,
					])
				);
				result.sessionExpired = true;
				this.lastErrors = result.errors;
				return result;
			}
			log.error('Submission failed', error);
			const errorMsg = error instanceof Error ? error.message : 'Unknown error';
			result.errors.push(`Submission failed: ${errorMsg}`);
			this.lastErrors = result.errors;
			return result;
		} finally {
			this.abortController = null;
		}
	}

	/**
	 * Retry only failed items.
	 * @param items - Full array of confirmed items (uses itemStatuses to find failures)
	 * @param locationId - Target location ID
	 * @param parentId - Optional parent item ID (for sub-items)
	 */
	async retryFailed(
		items: ConfirmedItem[],
		locationId: string | null,
		parentId: string | null,
		lookup = false
	) {
		return this.submitItems(items, locationId, parentId, lookup ? 'unknown' : 'failed', true);
	}

	/** Cancel ongoing submission */
	cancel(): void {
		if (this.abortController) {
			this.abortController.abort();
		}
	}

	/**
	 * Save submission result for success page display
	 * @param items - Confirmed items that were submitted
	 * @param locationName - Name of the target location
	 * @param locationId - ID of the target location
	 */
	saveResult(items: ConfirmedItem[], locationName: string | null, locationId: string | null): void {
		// Count successful items
		const successfulIndices = Object.entries(this.itemStatuses)
			.filter(([_, status]) => status === 'success' || status === 'partial_success')
			.map(([index]) => parseInt(index));

		const successfulItems = successfulIndices.map((i) => items[i]).filter(Boolean);

		// Calculate totals
		const itemNames = successfulItems.map((item) => item.name);
		const photoCount = successfulItems.reduce((count, item) => {
			let photos = 0;
			// Count primary image (compressed preferred, or custom thumbnail, or original file)
			if (item.compressedDataUrl || item.customThumbnail || item.originalFile) photos++;
			if (item.additionalImages) photos += item.additionalImages.length;
			return count + photos;
		}, 0);

		// Count unique tags across all items
		// eslint-disable-next-line svelte/prefer-svelte-reactivity -- Temporary collection for counting
		const allTagIds = new Set<string>();
		successfulItems.forEach((item) => {
			item.tag_ids?.forEach((id) => allTagIds.add(id));
		});

		// Build createdItems array from tracked IDs (include thumbnail and tags for success screen)
		const createdItems: Array<{
			id: string;
			name: string;
			thumbnail?: string;
			tag_ids?: string[];
		}> = [];
		for (const index of successfulIndices) {
			const createdId = this.createdItemIds.get(index);
			if (createdId && items[index]) {
				const item = items[index];
				// Use custom thumbnail, compressed image, or create object URL from original file
				const thumbnail =
					item.customThumbnail ||
					item.compressedDataUrl ||
					(item.originalFile ? URL.createObjectURL(item.originalFile) : undefined);
				createdItems.push({
					id: createdId,
					name: item.name,
					thumbnail,
					tag_ids: item.tag_ids ?? undefined,
				});
			}
		}

		this.lastResult = {
			itemCount: successfulItems.length,
			photoCount,
			tagCount: allTagIds.size,
			itemNames,
			locationName: locationName || 'Unknown',
			locationId: locationId || '',
			createdItems,
		};
	}

	// =========================================================================
	// RESET
	// =========================================================================

	/** Preserve known creations across reloads so recovery cannot resubmit them. */
	snapshot() {
		return {
			submissionIds: { ...this.submissionIds },
			itemStatuses: { ...this.itemStatuses },
			createdItemIds: Object.fromEntries(this.createdItemIds),
			lastErrors: [...this.lastErrors],
		};
	}

	restore(
		snapshot: NonNullable<import('#lib/services/serialize').StoredSession['submission']>
	): void {
		this.submissionIds = { ...snapshot.submissionIds };
		this.itemStatuses = Object.fromEntries(
			Object.entries(snapshot.itemStatuses).map(([i, status]) => [
				i,
				status === 'creating' ? 'unknown' : status === 'pending' ? 'failed' : status,
			])
		);
		this.createdItemIds.clear();
		for (const [index, id] of Object.entries(snapshot.createdItemIds)) {
			this.createdItemIds.set(Number(index), id);
		}
		this.lastErrors = [...snapshot.lastErrors];
	}

	/** Reset all submission state */
	reset(): void {
		// Abort any in-progress submission before clearing state
		if (this.abortController) {
			this.abortController.abort();
			this.abortController = null;
		}
		this.progress = null;
		this.itemStatuses = {};
		this.submissionIds = {};
		this.lastResult = null;
		this.lastErrors = [];
		this.createdItemIds.clear();
	}

	// =========================================================================
	// GETTERS
	// =========================================================================

	/** Check if there are any failed items */
	hasFailedItems(): boolean {
		return Object.values(this.itemStatuses).some((s) => s === 'failed');
	}

	/** Check if all items were successfully submitted */
	allItemsSuccessful(): boolean {
		return (
			Object.keys(this.itemStatuses).length > 0 &&
			Object.values(this.itemStatuses).every((s) => s === 'success' || s === 'partial_success')
		);
	}

	/** Check if submission is in progress */
	get isSubmitting(): boolean {
		return this.abortController !== null;
	}
}
