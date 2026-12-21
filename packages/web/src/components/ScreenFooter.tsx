import React, { createContext, useContext, useState } from "react";
import { createPortal } from "react-dom";
import { cn } from "@/lib/utils";

const ScreenFooterContext = createContext<HTMLElement | null>(null);

interface ScreenFooterProviderProps {
  children: (slot: React.ReactNode) => React.ReactNode;
  className?: string;
}

const ScreenFooterProvider: React.FC<ScreenFooterProviderProps> = ({
  children,
  className,
}) => {
  const [slot, setSlot] = useState<HTMLElement | null>(null);

  return (
    <ScreenFooterContext value={slot}>
      {children(
        <div className="border-t bg-background has-[>:empty]:hidden">
          <div
            ref={setSlot}
            className={cn("mx-auto flex gap-3 p-2", className)}
          />
        </div>
      )}
    </ScreenFooterContext>
  );
};

interface ScreenFooterProps {
  children: React.ReactNode;
}

const ScreenFooter: React.FC<ScreenFooterProps> = ({ children }) => {
  const slot = useContext(ScreenFooterContext);
  return slot && createPortal(children, slot);
};

export { ScreenFooter, ScreenFooterProvider };
