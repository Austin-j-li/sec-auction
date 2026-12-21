import { Button, Spinner } from '@fluentui/react-components';
import { InfoIcon, TrayIcon, WarningIcon, XCircleIcon, XIcon } from '@phosphor-icons/react';
import { text } from './api';

export function compact(value, max = 118) {
  const s = text(value);
  return s.length > max ? `${s.slice(0, max - 1)}…` : s;
}

export function friendlyDate(value) {
  if (!value) return '';
  const d = new Date(value);
  return Number.isNaN(d.getTime()) ? text(value) : d.toLocaleString();
}

export function Dot({ tone = 'muted', title }) {
  return <span className={`dot dot-${tone}`} title={title} aria-hidden={title ? undefined : 'true'}/>;
}

const GLYPHS = {
  error: [XCircleIcon, 'tone-error'],
  warning: [WarningIcon, 'tone-warning'],
  info: [InfoIcon, 'tone-muted'],
};

export function SeverityGlyph({ severity, size = 16 }) {
  const [Icon, cls] = GLYPHS[severity] || GLYPHS.info;
  return <Icon size={size} className={cls} aria-hidden="true"/>;
}

export function Message({ type = 'info', title, detail, children, className = '' }) {
  const [Icon] = GLYPHS[type] || GLYPHS.info;
  return <div className={`message ${type} ${className}`.trim()} role={type === 'error' ? 'alert' : 'status'}>
    <Icon size={20} aria-hidden="true"/>
    <div className="message-body">
      {title && <p className="message-title">{title}</p>}
      {detail && <p className="message-detail">{detail}</p>}
      {children}
    </div>
  </div>;
}

export function Loading({ label }) {
  return <div className="loading-state"><Spinner size="tiny" label={label}/></div>;
}

export function Empty({ children }) {
  return <div className="empty"><TrayIcon size={16} aria-hidden="true"/><span>{children}</span></div>;
}

export function Modal({ dialogRef, label, title, className = '', closeDisabled = false, onClose, children }) {
  return (
    <div className="modal-backdrop" role="presentation">
      <div className={`modal ${className}`.trim()} ref={dialogRef} role="dialog" aria-modal="true" aria-label={label}>
        <div className="modal-head">
          <h2>{title}</h2>
          <Button
            appearance="subtle"
            className="icon-button"
            disabled={closeDisabled}
            onClick={onClose}
            aria-label="Close"
            icon={<XIcon size={16}/>}
          />
        </div>
        {children}
      </div>
    </div>
  );
}
