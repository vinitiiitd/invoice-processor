// Executed by n8n Code v2. Also exercised directly by the workflow unit tests.
const context = $('Extract State').last().json;
const response = $input.first().json;
const status = Number(response.statusCode || (response.error ? 503 : 200));
const body = response.body ?? response;
const out = {...context, http_status: status, route: 'next'};
if (status === 200 && body.fields) {
  out.extraction = body;
} else if (status === 202) {
  out.polls = (context.polls || 0) + 1;
  out.wait_seconds = Math.max(1, Math.min(30, Number(response.headers?.['retry-after'] || 2)));
  out.route = out.polls <= 90 ? 'poll' : 'error';
  out.error = out.route === 'error' ? {code: 'PROCESSING_TIMEOUT', message: 'Processing did not finish before the polling limit.'} : null;
  if (out.route === 'error') out.http_status = 504;
} else if (status === 409 && body.error?.code === 'IDEMPOTENCY_CONFLICT') {
  out.route = 'recheck'; // Hash check returns the existing result with explicit 409 provenance.
} else if ([429, 500, 502, 503, 504].includes(status) && (context.extract_attempt || 0) < 2) {
  out.wait_seconds = [5, 15][context.extract_attempt || 0];
  out.extract_attempt = (context.extract_attempt || 0) + 1;
  out.route = 'retry';
} else {
  out.route = 'error';
  out.error = body.error || {code: 'EXTRACTION_FAILED', message: 'Extraction failed.'};
  if (status < 400) out.http_status = 502;
}
return [{json: out}];
