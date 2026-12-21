import React from "react";
import { Bot } from "lucide-react";

import { Badge } from "@/components/ui/badge";
import { cn } from "@/lib/utils";
import type { BotKindEnum, NullEnum } from "@/api/generated/endpoints";

interface BotBadgeProps {
  botKind: BotKindEnum | NullEnum | null;
  className?: string;
}

export const BotBadge: React.FC<BotBadgeProps> = ({ botKind, className }) => (
  <Badge variant="secondary" className={cn("gap-1", className)}>
    <Bot className="size-3" />
    {botKind === "ai" ? "AI bot" : "Bot"}
  </Badge>
);
