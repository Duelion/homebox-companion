/**
 * Locations API endpoints
 */

import { request } from './client';
import { locationPreferences } from '$lib/stores/locationPreferences.svelte';
import type {
	Location,
	LocationTreeNode,
	LocationCreateRequest,
	LocationUpdateRequest,
} from '../types';

export const locations = {
	list: (filterChildren?: boolean, signal?: AbortSignal) => {
		const params = filterChildren !== undefined ? `?filter_children=${filterChildren}` : '';
		return request<Location[]>(`/locations${params}`, { signal });
	},

	tree: (signal?: AbortSignal) =>
		request<LocationTreeNode[]>(
			locationPreferences.showItemQuantities
				? '/locations/tree?include_item_totals=true'
				: '/locations/tree',
			{ signal }
		),

	get: (id: string) => request<Location>(`/locations/${id}?enrich=false`),

	create: (data: LocationCreateRequest) =>
		request<Location>('/locations', {
			method: 'POST',
			body: JSON.stringify(data),
		}),

	update: (id: string, data: LocationUpdateRequest) =>
		request<Location>(`/locations/${id}`, {
			method: 'PUT',
			body: JSON.stringify(data),
		}),
};
