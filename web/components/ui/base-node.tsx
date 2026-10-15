import * as React from "react";
import { cn } from "@/lib/utils";

/** React Flow UI's BaseNode (shadcn-based), owned in-repo. */
export const BaseNode = React.forwardRef<HTMLDivElement, React.HTMLAttributes<HTMLDivElement> & { selected?: boolean }>(
  ({ className, selected, ...props }, ref) => (
    <div
      ref={ref}
      className={cn("relative rounded-md border bg-card p-2 text-card-foreground shadow-sm", selected && "ring-2 ring-ring", className)}
      tabIndex={0}
      {...props}
    />
  ),
);
BaseNode.displayName = "BaseNode";
