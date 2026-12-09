import React from "react";
import { Bot } from "lucide-react";

import { Badge } from "@/components/ui/badge";
import { cn } from "@/lib/utils";

interface BotBadgeProps {
  className?: string;
}

export const BotBadge: React.FC<BotBadgeProps> = ({ className }) => (
  <Badge variant="secondary" className={cn("gap-1", className)}>
    <Bot className="size-3" />
    Bot
  </Badge>
);
