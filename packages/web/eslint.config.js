import js from "@eslint/js";
import globals from "globals";
import reactHooks from "eslint-plugin-react-hooks";
import reactRefresh from "eslint-plugin-react-refresh";
import tseslint from "typescript-eslint";
import mapTestsOnly from "./eslint-rules/map-tests-only.js";
import noComponentTests from "./eslint-rules/no-component-tests.js";
import noSuccessToast from "./eslint-rules/no-success-toast.js";

export default tseslint.config(
  {
    ignores: [
      "dist",
      "node_modules",
      "src/api/generated/**",
      "ios/**",
      "android/**",
    ],
  },
  {
    extends: [js.configs.recommended, ...tseslint.configs.recommended],
    files: ["**/*.{ts,tsx}"],
    languageOptions: {
      ecmaVersion: 2020,
      globals: globals.browser,
    },
    plugins: {
      "react-hooks": reactHooks,
      "react-refresh": reactRefresh,
      local: {
        rules: {
          "map-tests-only": mapTestsOnly,
          "no-component-tests": noComponentTests,
          "no-success-toast": noSuccessToast,
        },
      },
    },
    rules: {
      ...reactHooks.configs.recommended.rules,
      "react-refresh/only-export-components": "off",
      "local/map-tests-only": "error",
      "local/no-component-tests": "error",
      "local/no-success-toast": "error",
    },
  }
);
