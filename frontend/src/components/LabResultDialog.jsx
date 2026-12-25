import React, { useEffect, useState } from 'react';
import { X } from 'lucide-react';

const FIELD = 'w-full p-2 bg-brand-bg border border-brand-border rounded-xl text-xs text-brand-text focus:outline-none focus:border-brand-accent';

// Enter the result of a test in progress, or read the one recorded for a finished test.
export default function LabResultDialog({ test, onClose }) {
  const reading = test.status === 'Completed';
  const [value, setValue] = useState('');
  const [notes, setNotes] = useState('');
  const [saved, setSaved] = useState(null);
  const [message, setMessage] = useState(reading ? 'Loading…' : '');
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    if (!reading) return;
    fetch(`/api/v1/pathology/requests/${test.id}/result`)
      .then(async (res) => {
        const data = await res.json().catch(() => ({}));
        if (res.ok) {
          setSaved(data);
          setMessage('');
        } else {
          setMessage(data.detail || 'The result could not be loaded.');
        }
      })
      .catch(() => setMessage('The result could not be loaded.'));
  }, [reading, test.id]);

  useEffect(() => {
    const onKey = (event) => event.key === 'Escape' && onClose();
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [onClose]);

  const save = async (event) => {
    event.preventDefault();
    if (!value.trim()) return;
    setBusy(true);
    setMessage('');
    try {
      const res = await fetch('/api/v1/pathology/results', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ request_id: test.id, result_value: value, notes: notes.trim() || null }),
      });
      if (res.ok) {
        onClose();
        return;
      }
      const data = await res.json().catch(() => ({}));
      setMessage(typeof data.detail === 'string' ? data.detail : 'The result was not saved.');
    } catch {
      setMessage('The result was not saved. Check the connection and try again.');
    }
    setBusy(false);
  };

  return (
    <div className="fixed inset-0 z-[85] bg-black/50 backdrop-blur-sm flex items-center justify-center p-4">
      <div role="dialog" aria-modal="true" aria-label={`${test.test} result`} className="glass-panel w-full max-w-md rounded-2xl p-5 space-y-3">
        <div className="flex items-start justify-between gap-3">
          <div>
            <h3 className="font-black text-sm text-brand-text">{test.test}</h3>
            <p className="text-[11px] text-brand-muted">{test.patient} · request {test.id}</p>
          </div>
          <button type="button" aria-label="Close" onClick={onClose} className="p-1 text-brand-muted hover:text-brand-text cursor-pointer">
            <X className="w-4 h-4" />
          </button>
        </div>

        {message && <p role="alert" className="text-xs font-bold text-amber-500">{message}</p>}

        {reading && saved && (
          <dl className="text-xs text-brand-text space-y-2">
            <div><dt className="text-[10px] uppercase font-bold text-brand-muted">Result</dt><dd className="whitespace-pre-line font-semibold">{saved.result_value}</dd></div>
            <div><dt className="text-[10px] uppercase font-bold text-brand-muted">Notes</dt><dd className="whitespace-pre-line">{saved.notes || '—'}</dd></div>
          </dl>
        )}

        {!reading && (
          <form onSubmit={save} className="space-y-3">
            <label className="block text-[10px] uppercase font-bold text-brand-muted">
              Result value
              <textarea required autoFocus rows={3} maxLength={2000} value={value} onChange={(e) => setValue(e.target.value)}
                placeholder="e.g. Haemoglobin 9.8 g/dL (low)" className={`${FIELD} mt-1 normal-case font-semibold`} />
            </label>
            <label className="block text-[10px] uppercase font-bold text-brand-muted">
              Notes (optional)
              <textarea rows={2} maxLength={2000} value={notes} onChange={(e) => setNotes(e.target.value)} className={`${FIELD} mt-1 normal-case`} />
            </label>
            <p className="text-[10px] text-brand-muted">Saving tells the patient the result is ready. It cannot be changed here afterwards.</p>
            <button type="submit" disabled={busy || !value.trim()}
              className="w-full py-2 rounded-xl bg-brand-accent text-white text-xs font-extrabold disabled:opacity-50 cursor-pointer">
              {busy ? 'Saving…' : 'Save result'}
            </button>
          </form>
        )}
      </div>
    </div>
  );
}
