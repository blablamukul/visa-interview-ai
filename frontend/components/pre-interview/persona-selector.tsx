import { Check } from "lucide-react";

import {
  RuledList,
  RuledListData,
  RuledListItem,
} from "@/components/design/ruled-list";
import type { Persona } from "@/lib/case-api";

interface PersonaSelectorProps {
  onChange: (personaId: string) => void;
  personas: Persona[];
  selectedPersonaId: string;
}

export function PersonaSelector({
  onChange,
  personas,
  selectedPersonaId,
}: PersonaSelectorProps) {
  return (
    <fieldset>
      <legend className="sr-only">Choose an officer persona</legend>
      <RuledList className="list-enter">
        {personas.map((persona, index) => {
          const selected = persona.id === selectedPersonaId;
          return (
            <RuledListItem className="p-0" key={persona.id}>
              <label
                className={`grid min-h-24 cursor-pointer grid-cols-[2rem_minmax(0,1fr)_1.5rem] items-center gap-3 rounded-[6px] px-2 py-4 transition-colors duration-150 ease-[cubic-bezier(0.2,0,0,1)] focus-within:ring-2 focus-within:ring-accent focus-within:ring-offset-2 ${
                  selected ? "bg-surface-sunk" : "hover:bg-surface-sunk/60"
                }`}
              >
                <input
                  checked={selected}
                  className="sr-only"
                  name="officer-persona"
                  onChange={() => onChange(persona.id)}
                  type="radio"
                  value={persona.id}
                />
                <RuledListData className="self-start pt-1 text-ink-2">
                  {String(index + 1).padStart(2, "0")}
                </RuledListData>
                <span className="min-w-0">
                  <span className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
                    <h3 className="font-sans text-[1rem]/6 font-medium tracking-normal text-ink">
                      {persona.display_name}
                    </h3>
                    <span className="micro-label">
                      Patience · {persona.patience_label}
                    </span>
                  </span>
                  <span className="mt-1 block max-w-[54ch] text-[0.875rem]/[1.5] text-ink-2">
                    {persona.temperament}
                  </span>
                </span>
                <span
                  aria-hidden="true"
                  className={`grid size-5 place-items-center rounded-full border ${
                    selected
                      ? "border-accent bg-accent text-accent-ink"
                      : "border-line bg-surface text-transparent"
                  }`}
                >
                  <Check size={11} strokeWidth={2} />
                </span>
              </label>
            </RuledListItem>
          );
        })}
      </RuledList>
    </fieldset>
  );
}
