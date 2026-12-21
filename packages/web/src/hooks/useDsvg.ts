import { useQuery } from "@tanstack/react-query";
import axiosInstance from "../api/axiosInstance";
import {
  parseDsvg,
  type ParsedDsvg,
} from "../components/InteractiveMap/dsvgParser";
import { recordDsvgFailure } from "../components/InteractiveMap/mapTelemetry";

const fetchDsvg = async (svgUrl: string): Promise<ParsedDsvg> => {
  try {
    const response = await axiosInstance.get<string>(svgUrl, {
      anonymous: true,
      responseType: "text",
      transformResponse: data => data,
    });
    return parseDsvg(response.data);
  } catch (error) {
    recordDsvgFailure({ svgUrl, error });
    throw error;
  }
};

export const useDsvg = (svgUrl: string | null | undefined, enabled = true) => {
  return useQuery({
    queryKey: ["dsvg", svgUrl],
    queryFn: () => fetchDsvg(svgUrl as string),
    enabled: !!svgUrl && enabled,
    staleTime: Infinity,
    gcTime: Infinity,
  });
};
