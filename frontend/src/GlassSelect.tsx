import { useEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { AnimatePresence, motion } from "framer-motion";

export interface GlassOption {
  value: string;
  label: string;
}

interface GlassSelectProps {
  ariaLabel: string;
  className?: string;
  disabled?: boolean;
  options: GlassOption[];
  onChange: (value: string) => void;
  placeholder?: string;
  searchable?: boolean;
  value: string;
}

interface PopoverPosition {
  left: number;
  top: number;
  width: number;
}

export function GlassSelect({
  ariaLabel,
  className = "",
  disabled = false,
  options,
  onChange,
  placeholder = "Choose an option",
  searchable = false,
  value,
}: GlassSelectProps) {
  const triggerRef = useRef<HTMLButtonElement>(null);
  const popoverRef = useRef<HTMLDivElement>(null);
  const searchRef = useRef<HTMLInputElement>(null);
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState("");
  const [activeIndex, setActiveIndex] = useState(0);
  const [position, setPosition] = useState<PopoverPosition>({ left: 0, top: 0, width: 0 });
  const selected = options.find((option) => option.value === value);
  const filteredOptions = useMemo(() => {
    const normalized = query.trim().toLocaleLowerCase();
    return normalized.length === 0
      ? options
      : options.filter((option) => `${option.label} ${option.value}`.toLocaleLowerCase().includes(normalized));
  }, [options, query]);

  function updatePosition() {
    const trigger = triggerRef.current;
    if (!trigger) return;
    const bounds = trigger.getBoundingClientRect();
    const width = Math.min(Math.max(bounds.width, 220), window.innerWidth - 24);
    const maxHeight = Math.min(360, window.innerHeight - 24);
    const preferredTop = bounds.bottom + 8;
    const top = preferredTop + maxHeight <= window.innerHeight - 12
      ? preferredTop
      : Math.max(12, bounds.top - maxHeight - 8);
    setPosition({
      left: Math.min(Math.max(bounds.left, 12), window.innerWidth - width - 12),
      top,
      width,
    });
  }

  function openMenu() {
    if (disabled) return;
    updatePosition();
    setOpen(true);
  }

  function closeMenu(restoreFocus = false) {
    setOpen(false);
    setQuery("");
    if (restoreFocus) window.requestAnimationFrame(() => triggerRef.current?.focus());
  }

  function choose(option: GlassOption) {
    onChange(option.value);
    closeMenu(true);
  }

  useEffect(() => {
    if (!open) return undefined;
    const reposition = () => updatePosition();
    const onPointerDown = (event: PointerEvent) => {
      const target = event.target;
      if (!(target instanceof Node)) return;
      if (triggerRef.current?.contains(target) || popoverRef.current?.contains(target)) return;
      closeMenu();
    };
    window.addEventListener("resize", reposition);
    window.addEventListener("scroll", reposition, true);
    window.addEventListener("pointerdown", onPointerDown);
    if (searchable) window.requestAnimationFrame(() => searchRef.current?.focus());
    return () => {
      window.removeEventListener("resize", reposition);
      window.removeEventListener("scroll", reposition, true);
      window.removeEventListener("pointerdown", onPointerDown);
    };
  }, [open, searchable]);

  useEffect(() => {
    setActiveIndex(Math.max(0, filteredOptions.findIndex((option) => option.value === value)));
  }, [filteredOptions, value]);

  function handleKeyDown(key: string) {
    if (key === "Escape") {
      closeMenu(true);
      return;
    }
    if (!open) {
      if (key === "ArrowDown" || key === "Enter" || key === " ") {
        openMenu();
      }
      return;
    }
    if (key === "ArrowDown") {
      setActiveIndex((index) => Math.min(index + 1, Math.max(0, filteredOptions.length - 1)));
    } else if (key === "ArrowUp") {
      setActiveIndex((index) => Math.max(0, index - 1));
    } else if (key === "Enter") {
      const option = filteredOptions[activeIndex];
      if (option) choose(option);
    }
  }

  return (
    <>
      <motion.button
        aria-expanded={open}
        aria-haspopup="listbox"
        aria-label={`${ariaLabel}: ${selected?.label ?? placeholder}`}
        className={`glass-select ${className}`.trim()}
        disabled={disabled}
        onClick={() => (open ? closeMenu() : openMenu())}
        onKeyDown={(event) => {
          if (event.key === "ArrowDown" || event.key === "ArrowUp" || event.key === "Enter" || event.key === " " || event.key === "Escape") {
            event.preventDefault();
            handleKeyDown(event.key);
          }
        }}
        ref={triggerRef}
        type="button"
        whileTap={{ scale: 0.98 }}
      >
        <span className="glass-select-value">{selected?.label ?? placeholder}</span>
        <span aria-hidden="true" className="glass-select-chevron">⌄</span>
      </motion.button>
      {createPortal(
        <AnimatePresence>
          {open && (
            <motion.div
              animate={{ opacity: 1, scale: 1, y: 0 }}
              className="glass-select-popover"
              exit={{ opacity: 0, scale: 0.97, y: -4 }}
              initial={{ opacity: 0, scale: 0.96, y: -7 }}
              ref={popoverRef}
              role="presentation"
              style={{ left: position.left, top: position.top, transformOrigin: "top", width: position.width }}
              transition={{ type: "spring", stiffness: 470, damping: 34, mass: 0.7 }}
            >
              {searchable && (
                <input
                  aria-label={`Search ${ariaLabel.toLocaleLowerCase()}`}
                  className="glass-select-search"
                  onChange={(event) => setQuery(event.currentTarget.value)}
                  onKeyDown={(event) => {
                    if (["ArrowDown", "ArrowUp", "Enter", "Escape"].includes(event.key)) {
                      event.preventDefault();
                      handleKeyDown(event.key);
                    }
                  }}
                  placeholder="Filter options…"
                  ref={searchRef}
                  value={query}
                />
              )}
              <div aria-label={ariaLabel} className="glass-select-options" role="listbox">
                {filteredOptions.map((option, index) => (
                  <motion.button
                    aria-selected={option.value === value}
                    className={index === activeIndex ? "glass-select-option active" : "glass-select-option"}
                    key={option.value}
                    onClick={() => choose(option)}
                    onMouseEnter={() => setActiveIndex(index)}
                    role="option"
                    type="button"
                    whileTap={{ scale: 0.98 }}
                  >
                    <span>{option.label}</span><span aria-hidden="true" className="glass-select-check">{option.value === value ? "✓" : ""}</span>
                  </motion.button>
                ))}
                {filteredOptions.length === 0 && <p className="glass-select-empty">No matching options.</p>}
              </div>
            </motion.div>
          )}
        </AnimatePresence>,
        document.body,
      )}
    </>
  );
}
