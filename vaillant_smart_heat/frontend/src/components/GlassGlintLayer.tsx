import React, { useCallback, useEffect, useRef } from 'react';

const GLINT_RADIUS = 140;

export function useGlassGlint() {
  const orbRef = useRef<HTMLDivElement>(null);
  const rectRef = useRef<DOMRect | null>(null);
  const rafRef = useRef<number | null>(null);
  const nextPosRef = useRef<{ x: number; y: number } | null>(null);

  useEffect(() => {
    return () => {
      if (rafRef.current !== null) {
        cancelAnimationFrame(rafRef.current);
        rafRef.current = null;
      }
    };
  }, []);

  const onPointerEnter = useCallback((e: React.PointerEvent<HTMLElement>) => {
    if (e.pointerType !== 'mouse') return;
    rectRef.current = e.currentTarget.getBoundingClientRect();
    if (orbRef.current) {
      orbRef.current.style.opacity = '1';
    }
  }, []);

  const onPointerMove = useCallback((e: React.PointerEvent<HTMLElement>) => {
    if (e.pointerType !== 'mouse' || !orbRef.current) return;
    const rect = rectRef.current ?? e.currentTarget.getBoundingClientRect();
    rectRef.current = rect;
    nextPosRef.current = {
      x: e.clientX - rect.left - GLINT_RADIUS,
      y: e.clientY - rect.top - GLINT_RADIUS,
    };
    if (rafRef.current === null) {
      rafRef.current = requestAnimationFrame(() => {
        rafRef.current = null;
        if (orbRef.current && nextPosRef.current) {
          orbRef.current.style.transform = `translate3d(${nextPosRef.current.x.toFixed(1)}px, ${nextPosRef.current.y.toFixed(1)}px, 0)`;
        }
      });
    }
  }, []);

  const onPointerLeave = useCallback(() => {
    rectRef.current = null;
    if (rafRef.current !== null) {
      cancelAnimationFrame(rafRef.current);
      rafRef.current = null;
    }
    if (orbRef.current) {
      orbRef.current.style.opacity = '0';
    }
  }, []);

  return {
    orbRef,
    glintHandlers: {
      onPointerEnter,
      onPointerMove,
      onPointerLeave,
    },
  };
}

interface GlassGlintLayerProps {
  orbRef: React.RefObject<HTMLDivElement>;
}

export const GlassGlintLayer: React.FC<GlassGlintLayerProps> = ({ orbRef }) => (
  <div className="glass-glint-clip" aria-hidden="true">
    <div ref={orbRef} className="glass-glint-orb" />
  </div>
);
