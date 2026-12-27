import type { TargetAndTransition, Transition } from "framer-motion";

export const LIQUID_EASE = [0.22, 1, 0.36, 1] as const;

export const LIQUID_SPRING: Transition = {
  type: "spring",
  stiffness: 420,
  damping: 34,
  mass: 0.8,
};

export const MICRO_TRANSITION: Transition = {
  duration: 0.18,
  ease: LIQUID_EASE,
};

export const TAP_SCALE: TargetAndTransition = {
  scale: 0.97,
};
