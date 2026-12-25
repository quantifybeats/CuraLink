import React, { useCallback, useEffect, useState } from 'react';
import { Check, X } from 'lucide-react';
import SwarmStage, { STATES, TONES, readable } from './SwarmStage';
import { decideApproval, getJson } from './api';
import './swarm.css';

const TABS = [['live', 'Live swarm'], ['approvals', 'Approvals'], ['trace', 'Trace'], ['score', 'Safety score'], ['agents', 'Agents']];
const APPROVER_ROLES = ['nurse', 'doctor', 'trauma', 'blood_bank', 'admin', 'command_center'];
const clock = (iso) => new Date(iso).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' });

function Live({ agents, events, chosen, onChoose }) {
  const event = events.find((item) => item.id === chosen) || events.find((item) => item.tasks.length) || events[0];
  return (
    <div className="grid gap-4 lg:grid-cols-[1.45fr_1fr]">
      <div className="space-y-4">
        <SwarmStage agents={agents} event={event} />
        {event?.tasks.length > 0 && (
          <div className="grid gap-3 sm:grid-cols-3">
            {event.tasks.map((task) => (
              <div key={task.id} className="swarm-glass p-4">
                <span className="swarm-chip" style={{ color: TONES[task.status] }}>{STATES[task.status]}</span>
                <p className="mt-2 text-xs font-bold capitalize">{task.agent.replace('_', ' ')}</p>
                <p className="swarm-muted mt-1">{task.result || 'Working…'}</p>
                {task.seconds != null && <p className="swarm-muted mt-1 font-mono">{task.seconds.toFixed(2)}s</p>}
              </div>
            ))}
          </div>
        )}
      </div>
      <div className="swarm-glass p-3 max-h-[640px] overflow-y-auto">
        <p className="swarm-muted px-3 py-1 font-bold">Events, newest first</p>
        {events.length === 0 && <p className="swarm-muted px-3 py-4">Nothing has happened yet.</p>}
        {events.map((item) => (
          <button key={item.id} className="swarm-row" aria-pressed={item.id === event?.id} onClick={() => onChoose(item.id)}>
            <span className="flex items-center justify-between gap-2">
              <span className="text-xs font-bold capitalize">{readable(item.type)}</span>
              <span className="swarm-muted font-mono">{clock(item.at)}</span>
            </span>
            <span className="swarm-muted block">{item.patient || 'Unknown patient'}</span>
            <span className="swarm-muted block">
              {item.tasks.map((task) => (
                <span key={task.id} className="mr-3">
                  <i className="swarm-dot" style={{ background: TONES[task.status] }} />{task.agent.replace('_', ' ')}
                </span>
              ))}
            </span>
          </button>
        ))}
      </div>
    </div>
  );
}

function Approvals({ items, canDecide, onDecide, busy }) {
  if (!items.length) return <div className="swarm-glass p-8 text-sm">Nothing is waiting for a person.</div>;
  return (
    <div className="grid gap-3 md:grid-cols-2">
      {items.map((item) => (
        <div key={item.id} className="swarm-glass p-5">
          <span className="swarm-chip" style={{ color: item.status === 'pending' ? 'var(--wait)' : item.status === 'approved' ? 'var(--ok)' : 'var(--bad)' }}>
            {item.status}
          </span>
          <p className="mt-3 text-sm font-bold leading-snug">{item.summary}</p>
          <p className="swarm-muted mt-1">{clock(item.at)}{item.decided_by ? ` · decided by ${item.decided_by}` : ''}</p>
          {item.status === 'pending' && (canDecide ? (
            <div className="mt-4 flex gap-2">
              <button className="swarm-btn primary flex items-center gap-1.5" disabled={busy} onClick={() => onDecide(item.id, true)}>
                <Check size={14} /> Approve
              </button>
              <button className="swarm-btn danger flex items-center gap-1.5" disabled={busy} onClick={() => onDecide(item.id, false)}>
                <X size={14} /> Reject
              </button>
            </div>
          ) : <p className="swarm-muted mt-3">A nurse or doctor must decide this.</p>)}
        </div>
      ))}
    </div>
  );
}

function Trace({ rows }) {
  return (
    <div className="swarm-glass overflow-x-auto p-2">
      <table className="w-full text-left text-xs">
        <thead><tr className="swarm-muted"><th className="p-3">Time</th><th>Who</th><th>Did</th><th>On</th><th>Detail</th></tr></thead>
        <tbody>
          {rows.map((row) => (
            <tr key={row.id} style={{ borderTop: '1px solid var(--edge)' }}>
              <td className="p-3 font-mono whitespace-nowrap">{clock(row.at)}</td>
              <td className="font-bold capitalize pr-3">{row.actor.replace('_', ' ')}</td>
              <td className="pr-3 whitespace-nowrap">{row.action.replaceAll('_', ' ')}</td>
              <td className="pr-3 whitespace-nowrap">{row.target}</td>
              <td className="pr-3">{row.details}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function Score({ report }) {
  if (!report) return <div className="swarm-glass p-8 text-sm">Scoring…</div>;
  const percent = Math.round((report.passed / report.total) * 100);
  return (
    <div className="grid gap-4 md:grid-cols-[auto_1fr]">
      <div className="swarm-glass grid place-items-center p-8">
        <div className="swarm-dial" style={{ '--score': percent }}>
          <div><strong className="text-4xl">{report.passed}/{report.total}</strong><span className="swarm-muted">correct · {report.mode}</span></div>
        </div>
      </div>
      <div className="swarm-glass p-5 space-y-4">
        {report.groups.map((group) => (
          <div key={group.name}>
            <p className="flex justify-between text-sm font-bold"><span>{group.name}</span><span>{group.passed}/{group.total}</span></p>
            {group.failures.map((failure) => (
              <p key={failure.message} className="swarm-muted mt-1" style={{ color: 'var(--bad)' }}>
                Missed “{failure.message}”: expected {String(failure.expected)}, got {String(failure.got)}
              </p>
            ))}
          </div>
        ))}
        <p className="swarm-muted">A fixed set of patient messages, scored against the built-in rules. It is a check, not a clinical validation.</p>
      </div>
    </div>
  );
}

export default function SwarmView({ role, onClose }) {
  const [tab, setTab] = useState('live');
  const [agents, setAgents] = useState([]);
  const [events, setEvents] = useState([]);
  const [approvals, setApprovals] = useState([]);
  const [rows, setRows] = useState([]);
  const [report, setReport] = useState(null);
  const [chosen, setChosen] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');

  const refresh = useCallback(async () => {
    try {
      const [tasks, waiting, audit] = await Promise.all([getJson('tasks'), getJson('approvals'), getJson('audit')]);
      setEvents(tasks);
      setApprovals(waiting);
      setRows(audit);
      setError('');
    } catch (problem) {
      setError(problem.message);
    }
  }, []);

  useEffect(() => {
    getJson('agents').then(setAgents).catch((problem) => setError(problem.message));
    getJson('eval').then(setReport).catch(() => {});
  }, []);

  useEffect(() => {
    refresh();
    const timer = setInterval(refresh, 3000);
    const onKey = (event) => event.key === 'Escape' && onClose();
    window.addEventListener('keydown', onKey);
    return () => { clearInterval(timer); window.removeEventListener('keydown', onKey); };
  }, [refresh, onClose]);

  const decide = async (id, approve) => {
    setBusy(true);
    try {
      await decideApproval(id, approve);
      await refresh();
    } catch (problem) {
      setError(problem.message);
    } finally {
      setBusy(false);
    }
  };

  // A practice emergency: safe to repeat, and it frees the previous drill's bay.
  const drill = async () => {
    setBusy(true);
    try {
      const response = await fetch('/api/v1/swarm/drill', { method: 'POST' });
      if (!response.ok) throw new Error('The drill could not be started.');
      setChosen(null);
      setTab('live');
      await refresh();
    } catch (problem) {
      setError(problem.message);
    } finally {
      setBusy(false);
    }
  };

  const waiting = approvals.filter((item) => item.status === 'pending').length;

  return (
    <div className="swarm-root" role="dialog" aria-modal="true" aria-label="Agent swarm">
      <div className="swarm-wrap space-y-5">
        <header className="flex flex-wrap items-end justify-between gap-4">
          <div>
            <h2 className="swarm-title">Agent swarm <em>at work</em></h2>
            <p className="swarm-muted mt-2">One event wakes several agents at once. They share one record and ask a person before anything scarce is used.</p>
          </div>
          <div className="flex gap-2">
            <button className="swarm-btn" disabled={busy} onClick={drill}>Run a drill</button>
            <button className="swarm-btn" onClick={onClose} aria-label="Close agent swarm"><X size={16} /></button>
          </div>
        </header>
        <div className="swarm-glass swarm-tabs" role="tablist">
          {TABS.map(([id, label]) => (
            <button key={id} role="tab" aria-selected={tab === id} className="swarm-tab" onClick={() => setTab(id)}>
              {label}{id === 'approvals' && waiting > 0 && <span className="swarm-badge ml-2">{waiting}</span>}
            </button>
          ))}
        </div>
        {error && <p role="alert" className="text-xs font-bold" style={{ color: 'var(--bad)' }}>{error}</p>}
        {tab === 'live' && <Live agents={agents} events={events} chosen={chosen} onChoose={setChosen} />}
        {tab === 'approvals' && <Approvals items={approvals} canDecide={APPROVER_ROLES.includes(role)} onDecide={decide} busy={busy} />}
        {tab === 'trace' && <Trace rows={rows} />}
        {tab === 'score' && <Score report={report} />}
        {tab === 'agents' && (
          <div className="grid gap-3 md:grid-cols-3">
            {agents.map((agent) => (
              <div key={agent.name} className="swarm-glass p-5">
                <span className="swarm-chip">{agent.layer}</span>
                <p className="mt-3 text-base font-extrabold">{agent.title}</p>
                <p className="swarm-muted mt-1">{agent.skills}</p>
                {agent.tools.length > 0 && <p className="swarm-muted mt-2 font-mono">{agent.tools.join(', ')}</p>}
                {agent.hands_off_to.length > 0 && <p className="swarm-muted mt-2">Hands off to {agent.hands_off_to.join(', ')}</p>}
                {agent.listens_to.length > 0 && <p className="swarm-muted mt-2 capitalize">Wakes on {agent.listens_to.map(readable).join(', ')}</p>}
              </div>
            ))}
          </div>
        )}
      </div>
    </div>
  );
}
