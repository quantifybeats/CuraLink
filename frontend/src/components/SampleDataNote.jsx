import React from 'react';
import { Info } from 'lucide-react';

// Shown on screens whose figures are fixed examples, so nobody reads them as live data.
export default function SampleDataNote({ what }) {
  return (
    <p role="note" className="flex items-center justify-center gap-2 px-4 py-1.5 text-[11px] font-bold bg-amber-500/15 text-amber-600 border-b border-amber-500/30">
      <Info className="w-3.5 h-3.5 shrink-0" />
      Sample data: {what} on this screen are examples, not live hospital figures.
    </p>
  );
}
