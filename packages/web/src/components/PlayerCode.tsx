import React from "react";

interface PlayerCodeProps {
  code: string | null | undefined;
}

export const PlayerCode: React.FC<PlayerCodeProps> = ({ code }) =>
  code ? (
    <span className="shrink-0 text-sm text-muted-foreground">#{code}</span>
  ) : null;
