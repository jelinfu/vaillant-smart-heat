import React, { useEffect, useState } from 'react';
import { AlertTriangle, Zap } from 'lucide-react';

interface GlassConfirmModalProps {
  open: boolean;
  title: string;
  description?: string;
  bullets?: string[];
  confirmLabel?: string;
  cancelLabel?: string;
  tone?: 'amber' | 'danger';
  busy?: boolean;
  onConfirm: () => void | Promise<void>;
  onCancel: () => void;
}

export const GlassConfirmModal: React.FC<GlassConfirmModalProps> = ({
  open,
  title,
  description,
  bullets,
  confirmLabel = '确认继续',
  cancelLabel = '取消',
  tone = 'amber',
  busy = false,
  onConfirm,
  onCancel,
}) => {
  const [rendered, setRendered] = useState(open);

  useEffect(() => {
    if (open) {
      setRendered(true);
      return;
    }
    const timer = window.setTimeout(() => {
      setRendered(false);
    }, 190);
    return () => window.clearTimeout(timer);
  }, [open]);

  useEffect(() => {
    if (!open) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape' && !busy) {
        onCancel();
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [open, busy, onCancel]);

  if (!rendered && !open) {
    return null;
  }

  const isDanger = tone === 'danger';

  return (
    <div
      data-open={open ? 'true' : 'false'}
      role="dialog"
      aria-modal="true"
      aria-label={title}
      onClick={(e) => {
        if (e.target === e.currentTarget && !busy) {
          onCancel();
        }
      }}
      className="glass-modal-backdrop fixed inset-0 z-50 flex items-center justify-center p-4"
    >
      <div
        className={`glass-modal-panel glass-surface w-full max-w-md rounded-[28px] p-5 sm:p-6 ${
          isDanger ? '!border-rose-300/35' : '!border-[#ffce8c]/35'
        }`}
      >
        <div className="flex items-start gap-3">
          <div
            className={`flex h-10 w-10 shrink-0 items-center justify-center rounded-2xl border ${
              isDanger
                ? 'border-rose-300/35 bg-rose-500/16 text-rose-200'
                : 'border-[#ffce8c]/40 bg-amber-400/18 text-[#FFD5A0]'
            }`}
          >
            {isDanger ? <AlertTriangle className="h-5 w-5" /> : <Zap className="h-5 w-5" />}
          </div>
          <div className="min-w-0 flex-1">
            <h3 className="text-sm font-semibold tracking-[-0.015em] text-[#FFF9F0] sm:text-base">
              {title}
            </h3>
            {description && (
              <p className="mt-1.5 text-xs leading-relaxed text-[#E6D2BA]/85">{description}</p>
            )}
            {bullets && bullets.length > 0 && (
              <ul className="mt-2.5 list-disc space-y-1.5 pl-4 text-xs leading-relaxed text-[#E6D2BA]/82">
                {bullets.map((item, idx) => (
                  <li key={idx}>{item}</li>
                ))}
              </ul>
            )}
          </div>
        </div>
        <div className="mt-5 flex items-center justify-end gap-2.5">
          <button
            type="button"
            disabled={busy}
            onClick={onCancel}
            className="glass-button rounded-xl px-4 py-2 text-xs font-medium text-[#F5E8D8] disabled:opacity-45"
          >
            {cancelLabel}
          </button>
          <button
            type="button"
            disabled={busy}
            onClick={onConfirm}
            className={
              isDanger
                ? 'glass-press rounded-xl border border-rose-300/45 bg-rose-500/80 px-4 py-2 text-xs font-semibold text-[#FFF9F0] hover:bg-rose-500/90 disabled:opacity-45'
                : 'glass-button-primary rounded-xl px-4 py-2 text-xs font-semibold disabled:opacity-45'
            }
          >
            {confirmLabel}
          </button>
        </div>
      </div>
    </div>
  );
};
