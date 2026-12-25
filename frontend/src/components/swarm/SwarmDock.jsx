import React, { useCallback, useEffect, useState } from 'react';
import { Network } from 'lucide-react';
import SwarmView from './SwarmView';
import { getJson } from './api';
import './swarm.css';

// The staff button that opens the swarm screen, with a count of requests waiting for a person.
export default function SwarmDock({ role }) {
  const [open, setOpen] = useState(false);
  const [waiting, setWaiting] = useState(0);
  const close = useCallback(() => setOpen(false), []);

  useEffect(() => {
    if (open) return undefined;
    const check = () => getJson('approvals')
      .then((items) => setWaiting(items.filter((item) => item.status === 'pending').length))
      .catch(() => {});
    check();
    const timer = setInterval(check, 15000);
    return () => clearInterval(timer);
  }, [open]);

  if (open) return <SwarmView role={role} onClose={close} />;
  return (
    <button className="swarm-dock" onClick={() => setOpen(true)}>
      <Network size={16} /> Agent swarm
      {waiting > 0 && <span className="swarm-badge">{waiting}</span>}
    </button>
  );
}
