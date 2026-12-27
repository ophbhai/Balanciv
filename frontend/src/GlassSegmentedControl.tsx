import { type ReactNode, useCallback, useLayoutEffect, useRef, useState } from "react";
import { animate, motion, useMotionValue } from "framer-motion";
import { LIQUID_SPRING, TAP_SCALE } from "./motion";

export interface GlassSegmentOption<T extends string> {
  value: T;
  label: ReactNode;
  ariaLabel?: string;
  disabled?: boolean;
}

export interface GlassSegmentedControlProps<T extends string> {
  options: ReadonlyArray<GlassSegmentOption<T>>;
  value: T;
  onChange: (value: T) => void;
  ariaLabel: string;
  role?: "tablist" | "group" | "radiogroup";
  size?: "sm" | "md" | "lg";
  className?: string;
}

export function GlassSegmentedControl<T extends string>({
  options,
  value,
  onChange,
  ariaLabel,
  role = "tablist",
  size = "md",
  className,
}: GlassSegmentedControlProps<T>) {
  const trackRef = useRef<HTMLDivElement>(null);
  const buttonRefs = useRef<Map<T, HTMLButtonElement>>(new Map());
  const initializedRef = useRef(false);
  const prevValueRef = useRef<T>(value);
  const targetXRef = useRef<number | null>(null);
  const targetWidthRef = useRef<number | null>(null);
  const optionsSignature = options.map((option) => option.value).join("\0");

  const thumbX = useMotionValue(0);
  const thumbWidth = useMotionValue(0);
  const [thumbReady, setThumbReady] = useState(false);

  const syncIndicator = useCallback(
    (shouldAnimate: boolean) => {
      const button = buttonRefs.current.get(value);
      if (!button) {
        setThumbReady(false);
        return;
      }
      const nextX = button.offsetLeft;
      const nextWidth = button.offsetWidth;
      if (nextWidth <= 0) return;

      if (!initializedRef.current) {
        thumbX.stop();
        thumbWidth.stop();
        thumbX.set(nextX);
        thumbWidth.set(nextWidth);
        targetXRef.current = nextX;
        targetWidthRef.current = nextWidth;
        initializedRef.current = true;
        setThumbReady(true);
        return;
      }

      if (!shouldAnimate) {
        // Avoid interrupting an in-flight spring when only parent identity re-rendered.
        if (targetXRef.current === nextX && targetWidthRef.current === nextWidth) {
          return;
        }
        thumbX.stop();
        thumbWidth.stop();
        thumbX.set(nextX);
        thumbWidth.set(nextWidth);
        targetXRef.current = nextX;
        targetWidthRef.current = nextWidth;
        setThumbReady(true);
        return;
      }

      targetXRef.current = nextX;
      targetWidthRef.current = nextWidth;
      setThumbReady(true);
      animate(thumbX, nextX, LIQUID_SPRING);
      animate(thumbWidth, nextWidth, LIQUID_SPRING);
    },
    [thumbWidth, thumbX, value],
  );

  useLayoutEffect(() => {
    const valueChanged = prevValueRef.current !== value;
    prevValueRef.current = value;
    syncIndicator(initializedRef.current && valueChanged);
  }, [optionsSignature, syncIndicator, value]);

  useLayoutEffect(() => {
    const track = trackRef.current;
    if (!track || typeof ResizeObserver === "undefined") return undefined;
    const observer = new ResizeObserver(() => {
      syncIndicator(false);
    });
    observer.observe(track);
    for (const button of buttonRefs.current.values()) {
      observer.observe(button);
    }
    return () => observer.disconnect();
  }, [optionsSignature, syncIndicator]);

  const setButtonRef = useCallback(
    (optionValue: T) => (node: HTMLButtonElement | null) => {
      if (node) {
        buttonRefs.current.set(optionValue, node);
      } else {
        buttonRefs.current.delete(optionValue);
      }
    },
    [],
  );

  const trackClassName = [
    "glass-segmented-track",
    `size-${size}`,
    className ?? "",
  ]
    .filter(Boolean)
    .join(" ");

  return (
    <div aria-label={ariaLabel} className={trackClassName} ref={trackRef} role={role}>
      <motion.span
        aria-hidden="true"
        className="glass-segmented-thumb"
        style={{
          x: thumbX,
          width: thumbWidth,
          opacity: thumbReady ? 1 : 0,
        }}
      />
      {options.map((option) => {
        const active = option.value === value;
        const itemRole = role === "tablist" ? "tab" : role === "radiogroup" ? "radio" : undefined;
        return (
          <motion.button
            aria-checked={role === "radiogroup" ? active : undefined}
            aria-label={option.ariaLabel}
            aria-pressed={role === "group" ? active : undefined}
            aria-selected={role === "tablist" ? active : undefined}
            className={active ? "glass-segmented-option active" : "glass-segmented-option"}
            disabled={option.disabled}
            key={option.value}
            onClick={() => {
              if (!option.disabled && option.value !== value) {
                onChange(option.value);
              }
            }}
            ref={setButtonRef(option.value)}
            role={itemRole}
            type="button"
            whileTap={option.disabled ? undefined : TAP_SCALE}
          >
            <span className="glass-segmented-label">{option.label}</span>
          </motion.button>
        );
      })}
    </div>
  );
}
