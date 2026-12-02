const crypto = require('crypto');
const attachments = [];
for (const [index, item] of $input.all().entries()) {
  const messageId = item.json.messageId || item.json.metadata?.['message-id'];
  for (const [key, meta] of Object.entries(item.binary || {})) {
    const filename = String(meta.fileName || key || 'invoice.pdf');
    if (meta.mimeType !== 'application/pdf' && !filename.toLowerCase().endsWith('.pdf')) continue;
    const bytes = await this.helpers.getBinaryDataBuffer(index, key);
    let id = crypto.randomUUID();
    if (messageId) {
      const digest = crypto.createHash('sha256').update(JSON.stringify([messageId, key, filename])).update(bytes).digest();
      digest[6] = (digest[6] & 15) | 64;
      digest[8] = (digest[8] & 63) | 128;
      const hex = digest.toString('hex');
      id = [hex.slice(0,8), hex.slice(8,12), hex.slice(12,16), hex.slice(16,20), hex.slice(20,32)].join('-');
    }
    attachments.push({json: {request_id: id, filename: filename.slice(0,255),
      file_base64: bytes.toString('base64'), source_message: index, email_from: item.json.from},
      pairedItem: {item: index}});
  }
}
return attachments;
