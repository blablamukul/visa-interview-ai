import { AudioLines, Check, Volume1, Volume2 } from "lucide-react";
import type { KeyboardEvent } from "react";

import {
  RuledList,
  RuledListItem,
} from "@/components/design/ruled-list";
import type { RealismLevel } from "@/lib/case-api";

import { REALISM_OPTIONS } from "./pre-interview-state";

const icons = {
  clean: Volume1,
  standard: Volume2,
  full_consulate: AudioLines,
} as const;

interface RealismSelectorProps {
  onChange: (level: RealismLevel) => void;
  value: RealismLevel;
}

export function nextRealismIndex(
  currentIndex: number,
  key: string,
  optionCount: number,
): number | null {
  if (optionCount < 1) return null;
  if (key === "Home") return 0;
  if (key === "End") return optionCount - 1;
  if (key === "ArrowRight" || key === "ArrowDown") {
    return (currentIndex + 1) % optionCount;
  }
  if (key === "ArrowLeft" || key === "ArrowUp") {
    return (currentIndex - 1 + optionCount) % optionCount;
  }
  return null;
}

export function RealismSelector({ onChange, value }: RealismSelectorProps) {
  const handleKeyDown = (
    event: KeyboardEvent<HTMLButtonElement>,
    currentIndex: number,
  ) => {
    const nextIndex = nextRealismIndex(
      currentIndex,
      event.key,
      REALISM_OPTIONS.length,
    );
    if (nextIndex === null) return;

    event.preventDefault();
    onChange(REALISM_OPTIONS[nextIndex].id);
    const radios =
      event.currentTarget.parentElement?.parentElement?.querySelectorAll<HTMLButtonElement>(
        '[role="radio"]',
      );
    window.requestAnimationFrame(() => radios?.[nextIndex]?.focus());
  };

  return (
    <RuledList aria-label="Interview realism level" role="radiogroup">
      {REALISM_OPTIONS.map((option, index) => {
        const active = option.id === value;
        const Icon = icons[option.id];
        return (
          <RuledListItem className="p-0" key={option.id}>
            <button
              aria-checked={active}
              className={`grid min-h-20 w-full grid-cols-[2rem_minmax(0,1fr)_1.5rem] items-center gap-3 rounded-[6px] px-2 py-4 text-left transition-colors duration-150 ease-[cubic-bezier(0.2,0,0,1)] ${
                active ? "bg-surface-sunk" : "hover:bg-surface-sunk/60"
              }`}
              onClick={() => onChange(option.id)}
              onKeyDown={(event) => handleKeyDown(event, index)}
              role="radio"
              tabIndex={active ? 0 : -1}
              type="button"
            >
              <Icon
                aria-hidden="true"
                className={active ? "text-accent" : "text-ink-2"}
                size={18}
                strokeWidth={1.5}
              />
              <span className="min-w-0">
                <span className="block text-[0.875rem]/5 font-medium text-ink">
                  {option.label}
                </span>
                <span className="mt-1 block text-[0.75rem]/5 text-ink-2">
                  {option.description}
                </span>
              </span>
              <span
                aria-hidden="true"
                className={`grid size-5 place-items-center rounded-full border ${
                  active
                    ? "border-accent bg-accent text-accent-ink"
                    : "border-line bg-surface text-transparent"
                }`}
              >
                <Check size={11} strokeWidth={2} />
              </span>
            </button>
          </RuledListItem>
        );
      })}
    </RuledList>
  );
}
