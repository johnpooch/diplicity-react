import React from "react";
import { Bot } from "lucide-react";

import { Avatar, AvatarFallback, AvatarImage } from "@/components/ui/avatar";

interface MemberAvatarProps {
  name: string;
  picture: string | null;
  isBot: boolean;
  className?: string;
  fallbackClassName?: string;
  fallbackStyle?: React.CSSProperties;
}

export const MemberAvatar: React.FC<MemberAvatarProps> = ({
  name,
  picture,
  isBot,
  className,
  fallbackClassName,
  fallbackStyle,
}) => (
  <Avatar className={className}>
    {isBot ? (
      <AvatarFallback className={fallbackClassName} style={fallbackStyle}>
        <Bot role="img" aria-label="Robot" className="size-3/5" />
      </AvatarFallback>
    ) : (
      <>
        <AvatarImage src={picture ?? undefined} />
        <AvatarFallback className={fallbackClassName} style={fallbackStyle}>
          {name[0]?.toUpperCase() ?? "?"}
        </AvatarFallback>
      </>
    )}
  </Avatar>
);
