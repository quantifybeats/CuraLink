import React from 'react';
import { BellRing, Droplets, FlaskConical, Pill, Siren } from 'lucide-react';

// Where each hospital agent sits around the event, in percent of the stage.
const SEATS = {
  emergency: { x: 50, y: 14, Icon: Siren },
  blood_bank: { x: 84, y: 40, Icon: Droplets },
  lab: { x: 71, y: 82, Icon: FlaskConical },
  pharmacy: { x: 29, y: 82, Icon: Pill },
  followup: { x: 16, y: 40, Icon: BellRing },
};

export const TONES = {
  done: 'var(--ok)', running: 'var(--run)', queued: 'var(--run)',
  waiting_approval: 'var(--wait)', failed: 'var(--bad)',
};
export const STATES = { waiting_approval: 'needs approval', done: 'done', running: 'working', queued: 'queued', failed: 'failed' };
export const readable = (type) => (type || '').replaceAll('_', ' ').toLowerCase();

export default function SwarmStage({ agents, event }) {
  const tasks = Object.fromEntries((event?.tasks || []).map((task) => [task.agent, task]));
  const seated = agents.filter((agent) => SEATS[agent.name]);
  return (
    <div className="swarm-glass swarm-stage">
      <div className="swarm-floor">
        <div className="swarm-ring" style={{ width: '46%', height: '58%' }} />
        <div className="swarm-ring" style={{ width: '74%', height: '88%' }} />
        <svg className="swarm-beams" viewBox="0 0 100 100" preserveAspectRatio="none" aria-hidden="true">
          {seated.map(({ name }) => (
            <line key={name} x1="50" y1="50" x2={SEATS[name].x} y2={SEATS[name].y}
              className={tasks[name] ? 'lit' : undefined}
              style={tasks[name] ? { '--beam': TONES[tasks[name].status] } : undefined} />
          ))}
        </svg>
        {seated.map((agent) => {
          const { x, y, Icon } = SEATS[agent.name];
          const task = tasks[agent.name];
          return (
            <div key={agent.name} className={`swarm-node ${task ? 'awake' : ''}`} style={{ left: `${x}%`, top: `${y}%` }}
              title={task?.result || agent.skills}>
              <div className="swarm-orb" style={task ? { '--tone': TONES[task.status] } : undefined}>
                <Icon size={28} />
              </div>
              <div className="swarm-name">{agent.title}</div>
              <div className="swarm-state" style={task ? { color: TONES[task.status] } : undefined}>
                {task ? STATES[task.status] : 'resting'}
              </div>
            </div>
          );
        })}
        <div className="swarm-core">
          <strong>{event ? readable(event.type) : 'No events yet'}</strong>
          <span>{event ? event.patient || 'Unknown patient' : 'Press "Run a drill"'}</span>
        </div>
      </div>
    </div>
  );
}
