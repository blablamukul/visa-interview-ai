"use client";

import { useId, type KeyboardEvent, type ReactNode } from "react";

import styles from "./design-system.module.css";

export type FileTabItem<Value extends string = string> = {
  disabled?: boolean;
  label: ReactNode;
  meta?: ReactNode;
  value: Value;
};

type FileTabsProps<Value extends string> = {
  ariaLabel: string;
  children?: ReactNode;
  className?: string;
  items: readonly FileTabItem<Value>[];
  onValueChange: (value: Value) => void;
  panelClassName?: string;
  panelId?: string;
  value: Value;
};

function classNames(...values: Array<string | false | undefined>): string {
  return values.filter(Boolean).join(" ");
}

export function FileTabs<Value extends string>({
  ariaLabel,
  children,
  className,
  items,
  onValueChange,
  panelClassName,
  panelId,
  value,
}: FileTabsProps<Value>) {
  const generatedId = useId();
  const idPrefix = `file-tabs-${generatedId.replaceAll(":", "")}`;
  const resolvedPanelId = panelId ?? `${idPrefix}-panel`;
  const selectedIndex = items.findIndex((item) => item.value === value);
  const fallbackIndex = items.findIndex((item) => !item.disabled);
  const activeIndex = selectedIndex >= 0 ? selectedIndex : fallbackIndex;
  const activeItem = items[activeIndex];
  const tabId = (itemValue: Value) =>
    `${idPrefix}-${encodeURIComponent(itemValue)}`;
  const activeTabId = activeItem ? tabId(activeItem.value) : undefined;
  const hasPanel = children !== undefined;

  function selectAndFocusTab(
    item: FileTabItem<Value> | undefined,
  ) {
    if (!item) {
      return;
    }

    onValueChange(item.value);
    document.getElementById(tabId(item.value))?.focus();
  }

  function focusRelativeTab(direction: -1 | 1) {
    const enabledItems = items.filter((item) => !item.disabled);
    const currentIndex = enabledItems.findIndex(
      (item) => item.value === value,
    );
    const nextIndex =
      (currentIndex + direction + enabledItems.length) % enabledItems.length;
    selectAndFocusTab(enabledItems[nextIndex]);
  }

  function handleKeyDown(event: KeyboardEvent<HTMLButtonElement>) {
    if (event.key === "ArrowRight") {
      event.preventDefault();
      focusRelativeTab(1);
    } else if (event.key === "ArrowLeft") {
      event.preventDefault();
      focusRelativeTab(-1);
    } else if (event.key === "Home") {
      event.preventDefault();
      const first = items.find((item) => !item.disabled);
      selectAndFocusTab(first);
    } else if (event.key === "End") {
      event.preventDefault();
      const last = items.findLast((item) => !item.disabled);
      selectAndFocusTab(last);
    }
  }

  return (
    <div className={classNames(styles.fileTabsRoot, className)}>
      <div className={styles.fileTabsScroller}>
        <div aria-label={ariaLabel} className={styles.fileTabs} role="tablist">
          {items.map((item, index) => {
            const active = index === activeIndex;

            return (
              <button
                aria-controls={hasPanel ? resolvedPanelId : undefined}
                aria-selected={active}
                className={classNames(
                  styles.fileTab,
                  active && styles.fileTabActive,
                )}
                data-file-tab={item.value}
                disabled={item.disabled}
                id={tabId(item.value)}
                key={item.value}
                onClick={() => onValueChange(item.value)}
                onKeyDown={handleKeyDown}
                role="tab"
                tabIndex={active ? 0 : -1}
                type="button"
              >
                <span>{item.label}</span>
                {item.meta !== undefined ? (
                  <span className={styles.fileTabMeta}>{item.meta}</span>
                ) : null}
              </button>
            );
          })}
        </div>
      </div>
      {hasPanel && activeTabId ? (
        <FileTabPanel
          className={panelClassName}
          id={resolvedPanelId}
          labelledBy={activeTabId}
        >
          {children}
        </FileTabPanel>
      ) : null}
    </div>
  );
}

type FileTabPanelProps = {
  children: ReactNode;
  className?: string;
  id: string;
  labelledBy: string;
};

export function FileTabPanel({
  children,
  className,
  id,
  labelledBy,
}: FileTabPanelProps) {
  return (
    <section
      aria-labelledby={labelledBy}
      className={classNames(styles.fileTabPanel, className)}
      id={id}
      role="tabpanel"
      tabIndex={0}
    >
      {children}
    </section>
  );
}
