import axios, {
  AxiosError,
  AxiosRequestConfig,
  InternalAxiosRequestConfig,
} from "axios";
import { tokenStorage } from "../auth/tokenStorage";
import { taggedXhrAdapter } from "./requestTelemetry";

const diplictityApiBaseUrl =
  import.meta.env.VITE_DIPLICITY_API_BASE_URL || "http://localhost:8000";

const clientVersionHeaders = {
  "X-Client-Version": __APP_VERSION__,
};

declare module "axios" {
  interface AxiosRequestConfig {
    anonymous?: boolean;
  }
}

const REQUEST_TIMEOUT_MS = 30_000;

const axiosInstance = axios.create({
  baseURL: diplictityApiBaseUrl,
  timeout: REQUEST_TIMEOUT_MS,
  adapter: taggedXhrAdapter,
  transitional: { clarifyTimeoutError: true },
  headers: {
    "Content-Type": "application/json",
    ...clientVersionHeaders,
  },
});

axiosInstance.interceptors.request.use((config: InternalAxiosRequestConfig) => {
  if (config.anonymous) {
    config.headers.delete("Authorization");
    config.headers.delete("X-Client-Version");
    return config;
  }
  const { accessToken } = tokenStorage.getTokenState();
  if (accessToken && config.headers) {
    config.headers.Authorization = `Bearer ${accessToken}`;
  }
  return config;
});

let isRefreshing = false;
let failedQueue: Array<{
  resolve: (value?: unknown) => void;
  reject: (reason?: unknown) => void;
}> = [];

const processQueue = (error: Error | null) => {
  failedQueue.forEach(prom => {
    if (error) {
      prom.reject(error);
    } else {
      prom.resolve();
    }
  });

  failedQueue = [];
};

axiosInstance.interceptors.response.use(
  response => {
    if (!response.status) {
      throw new AxiosError(
        "Network Error",
        AxiosError.ERR_NETWORK,
        response.config,
        response.request
      );
    }
    return response;
  },
  async (error: AxiosError) => {
    const originalRequest = error.config as AxiosRequestConfig & {
      _retry?: boolean;
    };

    const { refreshToken } = tokenStorage.getTokenState();

    if (
      error.response?.status === 401 &&
      !originalRequest.anonymous &&
      !originalRequest._retry &&
      refreshToken
    ) {
      if (isRefreshing) {
        return new Promise((resolve, reject) => {
          failedQueue.push({ resolve, reject });
        })
          .then(() => {
            return axiosInstance(originalRequest);
          })
          .catch(err => {
            return Promise.reject(err);
          });
      }

      originalRequest._retry = true;
      isRefreshing = true;

      try {
        const refreshResult = await axios.post(
          `${diplictityApiBaseUrl}/api/token/refresh/`,
          {
            refresh: refreshToken,
          },
          { headers: clientVersionHeaders }
        );

        if (refreshResult.data?.access) {
          const { access, refresh } = refreshResult.data;
          tokenStorage.updateRefreshedTokens({
            accessToken: access,
            refreshToken: refresh,
          });

          processQueue(null);
          isRefreshing = false;

          return axiosInstance(originalRequest);
        }
      } catch (refreshError) {
        processQueue(refreshError as Error);
        tokenStorage.clearTokens();
        isRefreshing = false;
        return Promise.reject(refreshError);
      }
    }

    return Promise.reject(error);
  }
);

export default axiosInstance;

export const customInstance = <T>(config: AxiosRequestConfig): Promise<T> => {
  return axiosInstance(config).then(({ data }) => data);
};
