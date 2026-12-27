import { useCallback, useEffect, useId, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { AnimatePresence, motion } from "framer-motion";
import { LIQUID_EASE, LIQUID_SPRING, TAP_SCALE } from "./motion";

interface ProjectActionsMenuProps {
  projectName: string;
  isOpen: boolean;
  onToggle: () => void;
  onClose: () => void;
  onEdit: () => void;
  onDelete: () => void;
}

interface MenuPosition {
  left: number;
  top: number;
  placement: "bottom" | "top";
}

const MENU_WIDTH = 176;
const MENU_ESTIMATED_HEIGHT = 108;
const VIEWPORT_MARGIN = 12;
const MENU_GAP = 6;

export function ProjectActionsMenu({
  projectName,
  isOpen,
  onToggle,
  onClose,
  onEdit,
  onDelete,
}: ProjectActionsMenuProps) {
  const triggerRef = useRef<HTMLButtonElement>(null);
  const menuRef = useRef<HTMLDivElement>(null);
  const editItemRef = useRef<HTMLButtonElement>(null);
  const deleteItemRef = useRef<HTMLButtonElement>(null);
  const instanceId = useId();
  const [hoveredItem, setHoveredItem] = useState<"edit" | "delete" | null>(null);
  const [position, setPosition] = useState<MenuPosition>({
    left: 0,
    top: 0,
    placement: "bottom",
  });

  const updatePosition = useCallback((): boolean => {
    const trigger = triggerRef.current;
    if (!trigger) return false;
    const bounds = trigger.getBoundingClientRect();
    if (bounds.bottom < 0 || bounds.top > window.innerHeight) return false;
    const canPlaceBelow = bounds.bottom + MENU_GAP + MENU_ESTIMATED_HEIGHT <= window.innerHeight - VIEWPORT_MARGIN;
    const placement: "bottom" | "top" = canPlaceBelow ? "bottom" : "top";
    const preferredTop = placement === "bottom"
      ? bounds.bottom + MENU_GAP
      : Math.max(VIEWPORT_MARGIN, bounds.top - MENU_ESTIMATED_HEIGHT - MENU_GAP);
    const preferredLeft = bounds.right - MENU_WIDTH;
    const left = Math.min(
      Math.max(preferredLeft, VIEWPORT_MARGIN),
      window.innerWidth - MENU_WIDTH - VIEWPORT_MARGIN,
    );
    setPosition({ left, top: preferredTop, placement });
    return true;
  }, []);

  const closeAndRestoreFocus = useCallback(() => {
    onClose();
    window.requestAnimationFrame(() => triggerRef.current?.focus());
  }, [onClose]);

  useEffect(() => {
    if (!isOpen) {
      setHoveredItem(null);
      return undefined;
    }
    updatePosition();

    const handlePointerDown = (event: PointerEvent) => {
      const target = event.target;
      if (!(target instanceof Node)) return;
      if (triggerRef.current?.contains(target) || menuRef.current?.contains(target)) return;
      onClose();
    };

    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        event.preventDefault();
        closeAndRestoreFocus();
      }
    };

    const handleScrollOrResize = () => {
      if (!updatePosition()) onClose();
    };

    window.addEventListener("pointerdown", handlePointerDown);
    window.addEventListener("keydown", handleKeyDown);
    window.addEventListener("resize", handleScrollOrResize);
    window.addEventListener("scroll", handleScrollOrResize, true);
    return () => {
      window.removeEventListener("pointerdown", handlePointerDown);
      window.removeEventListener("keydown", handleKeyDown);
      window.removeEventListener("resize", handleScrollOrResize);
      window.removeEventListener("scroll", handleScrollOrResize, true);
    };
  }, [closeAndRestoreFocus, isOpen, onClose, updatePosition]);

  function handleTriggerClick() {
    if (!isOpen) {
      updatePosition();
    }
    onToggle();
  }

  function handleMenuKeyDown(event: React.KeyboardEvent<HTMLDivElement>) {
    if (event.key === "ArrowDown") {
      event.preventDefault();
      if (document.activeElement === editItemRef.current) {
        deleteItemRef.current?.focus();
      } else {
        editItemRef.current?.focus();
      }
    } else if (event.key === "ArrowUp") {
      event.preventDefault();
      if (document.activeElement === deleteItemRef.current) {
        editItemRef.current?.focus();
      } else {
        deleteItemRef.current?.focus();
      }
    }
  }

  return (
    <>
      <motion.button
        aria-expanded={isOpen}
        aria-haspopup="menu"
        aria-label={`More options for ${projectName}`}
        className={isOpen ? "project-menu-trigger open" : "project-menu-trigger"}
        onClick={handleTriggerClick}
        ref={triggerRef}
        type="button"
        whileTap={TAP_SCALE}
      >
        <svg aria-hidden="true" viewBox="0 0 16 16">
          <circle cx="3.5" cy="8" r="1.2" />
          <circle cx="8" cy="8" r="1.2" />
          <circle cx="12.5" cy="8" r="1.2" />
        </svg>
      </motion.button>
      {createPortal(
        <AnimatePresence>
          {isOpen && (
            <motion.div
              animate={{ opacity: 1, scale: 1, y: 0 }}
              aria-label={`Options for ${projectName}`}
              className="project-menu-popover"
              exit={{
                opacity: 0,
                scale: 0.97,
                y: position.placement === "bottom" ? -4 : 4,
                transition: { duration: 0.14, ease: LIQUID_EASE },
              }}
              initial={{
                opacity: 0,
                scale: 0.96,
                y: position.placement === "bottom" ? -6 : 6,
              }}
              onKeyDown={handleMenuKeyDown}
              onMouseLeave={() => setHoveredItem(null)}
              ref={menuRef}
              role="menu"
              style={{
                left: position.left,
                top: position.top,
                transformOrigin: position.placement === "bottom" ? "top right" : "bottom right",
                width: MENU_WIDTH,
              }}
              transition={LIQUID_SPRING}
            >
              <motion.button
                animate={{ opacity: 1, y: 0 }}
                className={hoveredItem === "edit" ? "project-menu-item active" : "project-menu-item"}
                initial={{ opacity: 0, y: 4 }}
                onClick={() => {
                  onClose();
                  onEdit();
                }}
                onFocus={() => setHoveredItem("edit")}
                onMouseEnter={() => setHoveredItem("edit")}
                ref={editItemRef}
                role="menuitem"
                transition={{ duration: 0.16, ease: LIQUID_EASE }}
                type="button"
                whileTap={{ scale: 0.985 }}
              >
                {hoveredItem === "edit" && (
                  <motion.span
                    aria-hidden="true"
                    className="project-menu-hover-pill"
                    layoutId={`project-menu-hover-${instanceId}`}
                    transition={LIQUID_SPRING}
                  />
                )}
                <svg aria-hidden="true" viewBox="0 0 16 16">
                  <path d="m3 11.8-.7 2.1 2.1-.7 8-8a1.5 1.5 0 0 0-2.1-2.1l-8 8Z" />
                  <path d="m9.3 4.2 2.5 2.5" />
                </svg>
                <span>Edit project</span>
              </motion.button>
              <div className="project-menu-divider" role="separator" />
              <motion.button
                animate={{ opacity: 1, y: 0 }}
                className={
                  hoveredItem === "delete"
                    ? "project-menu-item destructive active"
                    : "project-menu-item destructive"
                }
                initial={{ opacity: 0, y: 4 }}
                onClick={() => {
                  onClose();
                  onDelete();
                }}
                onFocus={() => setHoveredItem("delete")}
                onMouseEnter={() => setHoveredItem("delete")}
                ref={deleteItemRef}
                role="menuitem"
                transition={{ duration: 0.16, ease: LIQUID_EASE, delay: 0.018 }}
                type="button"
                whileTap={{ scale: 0.985 }}
              >
                {hoveredItem === "delete" && (
                  <motion.span
                    aria-hidden="true"
                    className="project-menu-hover-pill destructive"
                    layoutId={`project-menu-hover-${instanceId}`}
                    transition={LIQUID_SPRING}
                  />
                )}
                <svg aria-hidden="true" viewBox="0 0 16 16">
                  <path d="M2.5 4.5h11M6 4.5V2.8h4v1.7m2.2 0-.6 8.5H4.4l-.6-8.5M6.3 7v3.8m3.4-3.8v3.8" />
                </svg>
                <span>Delete project</span>
              </motion.button>
            </motion.div>
          )}
        </AnimatePresence>,
        document.body,
      )}
    </>
  );
}
