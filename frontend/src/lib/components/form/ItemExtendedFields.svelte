<script lang="ts">
	/**
	 * ItemExtendedFields - Collapsible panel for extended item fields
	 *
	 * Displays manufacturer, model, serial number, purchase info, and notes.
	 * Works with any object that implements the ItemExtended interface.
	 */
	import { itemPriceError } from '#lib/utils/itemValidation';
	import { slide } from 'svelte/transition';
	import { prefersReducedMotion } from 'svelte/motion';
	import ChevronDown from '@lucide/svelte/icons/chevron-down';
	import type { FormSize } from './types';
	import { getInputClass, getLabelClass } from './types';

	interface Props {
		quantity: number | undefined;
		manufacturer: string | null | undefined;
		modelNumber: string | null | undefined;
		serialNumber: string | null | undefined;
		purchasePrice: number | null | undefined;
		purchaseFrom: string | null | undefined;
		notes: string | null | undefined;
		expanded: boolean;
		size?: FormSize;
		disabled?: boolean;
		idPrefix?: string;
		onToggle: () => void;
	}

	let {
		quantity,
		manufacturer = $bindable(),
		modelNumber = $bindable(),
		serialNumber = $bindable(),
		purchasePrice = $bindable(),
		purchaseFrom = $bindable(),
		notes = $bindable(),
		expanded,
		size = 'md',
		disabled = false,
		idPrefix = 'extended',
		onToggle,
	}: Props = $props();

	let conversion = $state<{ total: number; quantity: number } | null>(null);
	const canUndo = $derived(
		conversion &&
			conversion.quantity === quantity &&
			purchasePrice === conversion.total / conversion.quantity
	);
	const priceError = $derived(itemPriceError(purchasePrice));

	// Check if any extended field has data
	const hasData = $derived(
		!!(manufacturer || modelNumber || serialNumber || purchasePrice || purchaseFrom || notes)
	);

	// Dynamic classes based on size
	const inputClass = $derived(getInputClass(size));
	const labelClass = $derived(getLabelClass(size));
	const spacing = $derived(size === 'sm' ? 'space-y-2.5' : 'space-y-4');
	const gridGap = $derived(size === 'sm' ? 'gap-2.5' : 'gap-3');
</script>

<div class="border-t border-neutral-700 pt-4">
	<button
		type="button"
		class="flex w-full items-center gap-2 text-body-sm text-neutral-400 hover:text-neutral-200"
		onclick={onToggle}
		aria-expanded={expanded}
	>
		<ChevronDown class="transition-transform {expanded ? 'rotate-180' : ''}" size={16} />
		<span>Extended Fields</span>
		{#if hasData}
			<span class="rounded bg-primary-500/20 px-1.5 py-0.5 text-caption text-primary-300">
				Has data
			</span>
		{/if}
	</button>

	{#if expanded}
		<div
			class="mt-4 {spacing}"
			transition:slide={{ duration: prefersReducedMotion.current ? 0 : 200 }}
		>
			<div class="grid grid-cols-2 {gridGap}">
				<div>
					<label for="{idPrefix}-manufacturer" class={labelClass}>Manufacturer</label>
					<input
						type="text"
						id="{idPrefix}-manufacturer"
						bind:value={manufacturer}
						placeholder="e.g. DeWalt"
						class={inputClass}
						{disabled}
					/>
				</div>
				<div>
					<label for="{idPrefix}-model" class={labelClass}>Model Number</label>
					<input
						type="text"
						id="{idPrefix}-model"
						bind:value={modelNumber}
						placeholder="e.g. DCD771C2"
						class={inputClass}
						{disabled}
					/>
				</div>
			</div>

			<div>
				<label for="{idPrefix}-serial" class={labelClass}>Serial Number</label>
				<input
					type="text"
					id="{idPrefix}-serial"
					bind:value={serialNumber}
					placeholder="e.g. SN123456789"
					class={inputClass}
					{disabled}
				/>
			</div>

			<div class="grid grid-cols-2 {gridGap}">
				<div>
					<label for="{idPrefix}-price" class={labelClass}>Purchase Price</label>
					<input
						type="number"
						id="{idPrefix}-price"
						step="any"
						min="0"
						bind:value={purchasePrice}
						oninput={() => (conversion = null)}
						aria-invalid={!!priceError}
						aria-describedby={priceError ? `${idPrefix}-price-error` : undefined}
						placeholder="0.00"
						class={inputClass}
						{disabled}
					/>
					{#if priceError}<p
							id="{idPrefix}-price-error"
							class="mt-1 text-body-sm text-error-400"
							aria-live="polite"
						>
							{priceError}
						</p>{/if}
				</div>
				<div>
					<label for="{idPrefix}-vendor" class={labelClass}>Purchased From</label>
					<input
						type="text"
						id="{idPrefix}-vendor"
						bind:value={purchaseFrom}
						placeholder="e.g. Amazon"
						class={inputClass}
						{disabled}
					/>
				</div>
			</div>

			{#if quantity && quantity > 1 && Number.isInteger(quantity)}
				<div class="text-body-sm text-neutral-300">
					<p>
						Enter the price per unit. {#if purchasePrice != null && !priceError}
							<strong class="tabular-nums">
								Total for {quantity}: {(purchasePrice * quantity).toLocaleString(undefined, {
									minimumFractionDigits: 2,
									maximumFractionDigits: 2,
								})}
							</strong>
						{/if}
					</p>
					{#if purchasePrice != null && purchasePrice > 0 && !priceError}
						<button
							type="button"
							class="min-h-touch text-primary-400 underline"
							{disabled}
							onclick={() => {
								if (canUndo && conversion) {
									purchasePrice = conversion.total;
									conversion = null;
								} else if (purchasePrice && quantity) {
									conversion = { total: purchasePrice, quantity };
									purchasePrice = purchasePrice / quantity;
								}
							}}
						>
							{#if canUndo}Undo pack conversion{:else}Use {purchasePrice.toLocaleString(undefined, {
									minimumFractionDigits: 2,
									maximumFractionDigits: 8,
								})} as the total for {quantity} instead{/if}
						</button>
					{/if}
				</div>
			{/if}
			<div>
				<label for="{idPrefix}-notes" class={labelClass}>Notes</label>
				<textarea
					id="{idPrefix}-notes"
					bind:value={notes}
					rows="2"
					placeholder="e.g., Good condition, minor scratches on left side"
					class="{inputClass} resize-none"
					{disabled}></textarea>
			</div>
		</div>
	{/if}
</div>
