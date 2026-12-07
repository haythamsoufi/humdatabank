// pages/api/data.js
// Same-origin proxy for form data: uses local store first, then Backoffice /api/v1/data when store is empty.

import { getDataFromStore, getFormItemsFromStore, getCountriesFromStore } from '../../lib/dataStore';
import { FDRS_TEMPLATE_ID } from '../../lib/constants';
import { backofficeAuthHeaders, peekBackofficeApiKey } from '../../lib/serverApiKey';
import { withRateLimit } from '../../lib/serverRateLimit';
import {
  adaptFlatDataPayload,
  collectFormItems,
  collectPaginatedData,
  DATA_PAGE_SIZE,
  collectPublishedFdrsRows,
  publishedFdrsSearchParams,
  shouldUsePublishedFdrsFeed,
} from '../../lib/apiContract.mjs';

const BACKOFFICE_URL = process.env.NEXT_PUBLIC_API_URL || process.env.INTERNAL_API_URL || 'http://localhost:5000';

// Server-only key (BACKOFFICE_API_KEY), no fallback: a missing key throws on the first Backoffice call.
function authHeaders() {
  return backofficeAuthHeaders();
}

async function fetchTemplateFormItems(templateId) {
  return collectFormItems(async (page) => {
    const url = `${BACKOFFICE_URL}/api/v1/form-items?template_id=${templateId}&per_page=1000&page=${page}`;
    const response = await fetch(url, {
      headers: authHeaders(),
      signal: AbortSignal.timeout(60000),
    });
    if (!response.ok) return null;
    return response.json();
  });
}

async function fetchFromBackoffice(reqQuery, filters, perPage) {
  const params = new URLSearchParams();
  params.set('template_id', String(filters.template_id || FDRS_TEMPLATE_ID));
  // `disagg` is not a /api/v1/data parameter (rows always carry disaggregation_data), so it is not sent.
  const pageSize = Math.min(perPage, DATA_PAGE_SIZE);
  params.set('per_page', String(pageSize));
  if (reqQuery.related) params.set('related', String(reqQuery.related));
  if (filters.period_name) params.set('period_name', filters.period_name);
  if (filters.indicator_bank_id) params.set('indicator_bank_id', String(filters.indicator_bank_id));
  if (filters.country_iso2) params.set('country_iso2', filters.country_iso2);
  if (filters.country_iso3) params.set('country_iso3', filters.country_iso3);
  if (filters.submission_type) params.set('submission_type', filters.submission_type);
  if (reqQuery.page) params.set('page', String(reqQuery.page));

  const templateId = filters.template_id || FDRS_TEMPLATE_ID;
  if (shouldUsePublishedFdrsFeed(templateId, { ...filters, ...reqQuery })) {
    try {
      const publishedRows = await collectPublishedFdrsRows(async (page, perPage) => {
        const publishedParams = new URLSearchParams(
          publishedFdrsSearchParams({ ...filters, ...reqQuery }, page, perPage),
        );
        const publishedUrl = `${BACKOFFICE_URL}/api/v1/fdrs/published-data?${publishedParams.toString()}`;
        const publishedResponse = await fetch(publishedUrl, {
          headers: authHeaders(),
          signal: AbortSignal.timeout(60000),
        });
        if (publishedResponse.status === 404) return null;
        if (!publishedResponse.ok) {
          throw new Error(`Published FDRS feed HTTP ${publishedResponse.status}`);
        }
        return publishedResponse.json();
      });
      if (publishedRows) {
        let formItems = [];
        try {
          formItems = await fetchTemplateFormItems(templateId);
        } catch (error) {
          console.warn('[api/data] Form items for published FDRS failed:', error?.message);
        }
        return {
          data: publishedRows,
          form_items: formItems,
          countries: [],
          total_items: publishedRows.length,
          total_pages: 1,
          current_page: 1,
          per_page: publishedRows.length,
          source: 'fdrs-published',
        };
      }
    } catch (error) {
      console.warn('[api/data] Published FDRS feed failed, using /api/v1/data:', error?.message);
    }
  }

  const fetchPage = async (page, size) => {
    const pageParams = new URLSearchParams(params);
    pageParams.set('page', String(page));
    pageParams.set('per_page', String(size));
    const response = await fetch(`${BACKOFFICE_URL}/api/v1/data?${pageParams.toString()}`, {
      headers: authHeaders(),
      signal: AbortSignal.timeout(60000),
    });
    if (!response.ok) {
      throw new Error(`/api/v1/data HTTP ${response.status}`);
    }
    return response.json();
  };

  // An explicit ?page= is a single-page request from the caller; otherwise follow total_pages and
  // fail loudly (throw) on truncation instead of returning a partial dataset.
  if (reqQuery.page) {
    return adaptFlatDataPayload(await fetchPage(Number(reqQuery.page) || 1, pageSize));
  }
  return adaptFlatDataPayload(
    await collectPaginatedData(fetchPage, { perPage: pageSize, label: '/api/v1/data' }),
  );
}

async function handler(req, res) {
  if (req.method !== 'GET') {
    return res.status(405).json({ error: 'Method not allowed' });
  }

  try {
    const filters = {
      country_iso3: req.query.country_iso3,
      country_iso2: req.query.country_iso2,
      period_name: req.query.period_name,
      indicator_bank_id: req.query.indicator_bank_id ? parseInt(req.query.indicator_bank_id, 10) : undefined,
      template_id: req.query.template_id ? parseInt(req.query.template_id, 10) : undefined,
      submission_type: req.query.submission_type,
    };
    Object.keys(filters).forEach(key => filters[key] === undefined && delete filters[key]);

    const returnFullResponse = req.query.returnFullResponse === 'true' || req.query.related === 'all';
    const perPage = Math.min(parseInt(req.query.per_page || req.query.perPage, 10) || DATA_PAGE_SIZE, DATA_PAGE_SIZE);
    const storeOnly = req.query.storeOnly === 'true' || req.query.storeOnly === '1';
    const forceApi = req.query.forceApi === 'true' || req.query.forceApi === '1';

    let data = [];
    let formItems = [];
    let countries = [];
    let pagination = {
      total_items: 0,
      total_pages: 1,
      current_page: 1,
      per_page: 0,
    };

    if (!forceApi && !storeOnly) {
      try {
        data = await getDataFromStore(filters);
        if (returnFullResponse) {
          formItems = await getFormItemsFromStore(filters);
          countries = await getCountriesFromStore();
        }
      } catch (storeError) {
        console.warn('[api/data] Store error, will try Backoffice:', storeError?.message);
      }
    }

    const needsBackoffice =
      BACKOFFICE_URL &&
      peekBackofficeApiKey() &&
      !storeOnly &&
      (forceApi || data.length === 0 || (returnFullResponse && formItems.length === 0));

    if (needsBackoffice) {
      try {
        const json = await fetchFromBackoffice(req.query, filters, perPage);
        if (json) {
          data = Array.isArray(json) ? json : (json.data || []);
          if (returnFullResponse) {
            if (Array.isArray(json.form_items) && json.form_items.length) {
              formItems = json.form_items;
            }
            if (Array.isArray(json.countries) && json.countries.length) {
              countries = json.countries;
            }
            pagination = {
              total_items: json.total_items ?? data.length,
              total_pages: json.total_pages ?? 1,
              current_page: json.current_page ?? 1,
              per_page: json.per_page ?? data.length,
            };
          }
          console.log(`[api/data] Backoffice returned ${data.length} items`);
        }
      } catch (proxyError) {
        // Includes truncation / incomplete-page errors from collectPaginatedData: never serve partial data as complete.
        console.error('[api/data] Backoffice fetch failed:', proxyError?.message);
      }
    }

    if (returnFullResponse) {
      return res.status(200).json({
        data,
        form_items: formItems,
        countries,
        total_items: pagination.total_items || data.length,
        total_pages: pagination.total_pages || 1,
        current_page: pagination.current_page || 1,
        per_page: pagination.per_page || data.length,
      });
    }
    res.status(200).json({ data, count: data.length });
  } catch (error) {
    console.error('Error in /api/data:', error);
    res.status(500).json({ error: error.message });
  }
}

export default withRateLimit(handler, 'api-data');
