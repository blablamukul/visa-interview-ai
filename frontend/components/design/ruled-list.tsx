import type {
  ComponentPropsWithoutRef,
  ElementType,
  ReactNode,
} from "react";

import styles from "./design-system.module.css";

type RuledListProps = ComponentPropsWithoutRef<"ul"> & {
  ordered?: boolean;
};

export function RuledList({
  className = "",
  ordered = false,
  ...props
}: RuledListProps) {
  const List: ElementType = ordered ? "ol" : "ul";

  return <List className={`${styles.ruledList} ${className}`} {...props} />;
}

export function RuledListItem({
  className = "",
  ...props
}: ComponentPropsWithoutRef<"li">) {
  return (
    <li className={`${styles.ruledListItem} ${className}`} {...props} />
  );
}

type RuledListDataProps = {
  children: ReactNode;
  className?: string;
};

export function RuledListData({
  children,
  className = "",
}: RuledListDataProps) {
  return (
    <span className={`${styles.ruledListData} ${className}`}>{children}</span>
  );
}
