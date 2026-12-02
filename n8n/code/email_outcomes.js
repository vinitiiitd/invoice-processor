const receipts = new Map();
const inputs = $('Extract PDF Attachments').all();
for (const [index, response] of $input.all().entries()) {
  const linked = response.pairedItem;
  const origin = inputs[(Array.isArray(linked) ? linked[0]?.item : linked?.item) ?? index]?.json;
  if (!origin) throw new Error('Missing originating attachment');
  const address = origin.email_from?.value?.[0]?.address ?? origin.email_from;
  const sender = typeof address === 'string' ? (address.match(/<([^<>]+)>/)?.[1] ?? address.trim()) : '';
  if (!/^[^\s,;<>\r\n@]+@[^\s,;<>\r\n@]+$/.test(sender)) throw new Error('Invalid sender mailbox');
  const outcome = response.json.body ?? response.json;
  const key = origin.source_message;
  if (!receipts.has(key)) receipts.set(key, {sender, lines: []});
  receipts.get(key).lines.push(origin.filename + ' — ' + (outcome.status || outcome.error?.code || 'PROCESSING_ERROR'));
}
return Array.from(receipts.values(), item => ({json: {sender: item.sender, summary: item.lines.join('\n')}}));
