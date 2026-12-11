// Download links for canonical JSON and read-only Excel audit workbooks.
// The server serves GET /api/deal/<slug>/export?version=<working|rev:N|version_id>&format=<json|xlsx>.

export function exportLinks(slug, version) {
  const base = `/api/deal/${encodeURIComponent(slug)}/export?version=${encodeURIComponent(version)}`;
  const past = /^rev:\d+$/.test(version);
  const subject = past ? `Revision ${version.slice(4)}` : version === 'working' ? 'Working copy' : `Version ${version}`;
  return {
    json: {
      href: `${base}&format=json`,
      title: `${subject} as canonical ledger-json-v1 JSON`,
    },
    xlsx: {
      href: `${base}&format=xlsx`,
      title: `${subject} as a read-only Excel audit workbook (projected from JSON with EDGAR Source sheet)`,
    },
  };
}
