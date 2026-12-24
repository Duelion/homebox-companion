import { request, requestScope, onInventoryChange } from '../api/client';
import type { Location, LocationTreeNode } from '../types';

const ttl = 5 * 60 * 1000;
type Entry<T> = { scope: string; expires: number; result: Promise<T>; controller: AbortController };

// Keep one snapshot per kind. A scope change can never reuse another session's data.
function snapshot<T>(fetchRows: (signal: AbortSignal) => Promise<T>) {
	let entry: Entry<T> | undefined;
	function clear() {
		entry?.controller.abort();
		entry = undefined;
	}
	function current() {
		if (entry && entry.scope === requestScope() && entry.expires > Date.now()) return entry;
		return undefined;
	}
	function load() {
		const cached = current();
		if (cached) return cached;
		clear();
		const controller = new AbortController();
		const result = fetchRows(controller.signal);
		entry = { scope: requestScope(), expires: Date.now() + ttl, result, controller };
		void result.catch(() => {
			if (entry?.controller === controller) clear();
		});
		return entry;
	}
	return { clear, current, load };
}

export const directCounts = snapshot((signal) => request<Location[]>('/locations', { signal }));
export const recursiveCounts = snapshot((signal) =>
	request<LocationTreeNode[]>('/locations/tree?include_item_totals=true', { signal })
);

let revision = $state(0);
export function countsRevision() {
	return revision;
}
export function clearCounts() {
	directCounts.clear();
	recursiveCounts.clear();
	revision++;
}
onInventoryChange(clearCounts);
