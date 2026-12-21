import { describe, it, expect, vi, beforeEach } from "vitest";

type StartSpan = (
  name: string,
  options: { attributes: Record<string, string | number> }
) => { end: () => void };

const { startSpanSpy, endSpy } = vi.hoisted(() => {
  const endSpy = vi.fn();
  const startSpanSpy = vi.fn<StartSpan>(() => ({ end: endSpy }));
  return { startSpanSpy, endSpy };
});

vi.mock("@opentelemetry/api", () => ({
  trace: { getTracer: () => ({ startSpan: startSpanSpy }) },
}));

const captureMessage = vi.fn();

vi.mock("@sentry/react", () => ({
  captureMessage: (...args: unknown[]) => captureMessage(...args),
}));

import { AxiosError, AxiosHeaders } from "axios";
import {
  recordInitialRender,
  recordGesture,
  recordRasterFailure,
  recordDsvgFailure,
} from "./mapTelemetry";

describe("mapTelemetry", () => {
  beforeEach(() => {
    startSpanSpy.mockClear();
    endSpy.mockClear();
    captureMessage.mockClear();
  });

  it("emits a map.initial_render span with render time and variant", () => {
    recordInitialRender({ variantId: "classical", renderMs: 12.5 });

    expect(startSpanSpy).toHaveBeenCalledWith(
      "map.initial_render",
      expect.objectContaining({
        attributes: expect.objectContaining({
          "map.variant_id": "classical",
          "map.render_ms": 12.5,
        }),
      })
    );
    expect(endSpy).toHaveBeenCalledTimes(1);
  });

  it("emits a map.gesture span with computed frame statistics", () => {
    recordGesture({
      variantId: "classical",
      gestureType: "pan",
      durationMs: 100,
      frameMs: [16, 16, 40, 16],
    });

    expect(startSpanSpy).toHaveBeenCalledWith(
      "map.gesture",
      expect.objectContaining({
        attributes: expect.objectContaining({
          "map.gesture_type": "pan",
          "map.duration_ms": 100,
          "map.median_frame_ms": 16,
          "map.p95_frame_ms": 40,
          "map.dropped_frame_pct": 25,
          "map.frame_count": 4,
        }),
      })
    );
    expect(endSpy).toHaveBeenCalledTimes(1);
  });

  it("defaults the implementation attribute to svg and honours an explicit value", () => {
    recordInitialRender({ variantId: "classical", renderMs: 1 });
    expect(startSpanSpy).toHaveBeenLastCalledWith(
      "map.initial_render",
      expect.objectContaining({
        attributes: expect.objectContaining({ "map.implementation": "svg" }),
      })
    );

    recordGesture({
      variantId: "classical",
      gestureType: "zoom",
      durationMs: 50,
      frameMs: [16, 16],
      implementation: "leaflet",
    });
    expect(startSpanSpy).toHaveBeenLastCalledWith(
      "map.gesture",
      expect.objectContaining({
        attributes: expect.objectContaining({
          "map.implementation": "leaflet",
        }),
      })
    );
  });

  it("emits a map.raster_failure span with the error message", () => {
    recordRasterFailure({
      variantId: "cold-war-1961",
      error: new Error("Failed to rasterise base map to PNG"),
      implementation: "leaflet",
    });

    expect(startSpanSpy).toHaveBeenCalledWith(
      "map.raster_failure",
      expect.objectContaining({
        attributes: expect.objectContaining({
          "map.variant_id": "cold-war-1961",
          "map.implementation": "leaflet",
          "map.error_message": "Failed to rasterise base map to PNG",
        }),
      })
    );
    expect(endSpy).toHaveBeenCalledTimes(1);
  });

  it("does not emit a gesture span when no frames were recorded", () => {
    recordGesture({
      variantId: "classical",
      gestureType: "zoom",
      durationMs: 50,
      frameMs: [],
    });

    expect(startSpanSpy).not.toHaveBeenCalled();
  });

  it("emits a map.dsvg_failure span and a Sentry event when the SVG fails to load", () => {
    const svgUrl = "https://api.example/variants/classical/svg/abc.svg";
    recordDsvgFailure({ svgUrl, error: new Error("Network Error") });

    expect(startSpanSpy).toHaveBeenCalledWith(
      "map.dsvg_failure",
      expect.objectContaining({
        attributes: expect.objectContaining({
          "map.svg_url": svgUrl,
          "map.error_message": "Network Error",
        }),
      })
    );
    expect(endSpy).toHaveBeenCalledTimes(1);
    expect(captureMessage).toHaveBeenCalledWith("Map SVG failed to load", {
      level: "error",
      fingerprint: ["map.dsvg_failure"],
      tags: { "map.svg_url": svgUrl },
      extra: { errorMessage: "Network Error", httpStatus: undefined },
    });
  });

  it("records the HTTP status of a failed SVG response", () => {
    const svgUrl = "https://api.example/variants/classical/svg/abc.svg";
    const error = new AxiosError(
      "Request failed with status code 404",
      "ERR_BAD_REQUEST",
      undefined,
      undefined,
      {
        status: 404,
        statusText: "Not Found",
        data: "",
        headers: {},
        config: { headers: new AxiosHeaders() },
      }
    );

    recordDsvgFailure({ svgUrl, error });

    expect(startSpanSpy).toHaveBeenCalledWith(
      "map.dsvg_failure",
      expect.objectContaining({
        attributes: expect.objectContaining({ "http.status_code": 404 }),
      })
    );
    expect(captureMessage).toHaveBeenCalledWith(
      "Map SVG failed to load",
      expect.objectContaining({
        extra: {
          errorMessage: "Request failed with status code 404",
          httpStatus: 404,
        },
      })
    );
  });
});
