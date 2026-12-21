export default {
  meta: {
    type: "problem",
    docs: {
      description: "Disallow success toasts",
    },
    schema: [],
    messages: {
      noSuccessToast:
        "Do not add success toasts; the UI state change is the confirmation. Only add one where it is explicitly asked for, and then add it to eslint-suppressions.json.",
    },
  },
  create(context) {
    const toastNames = new Set();
    return {
      ImportDeclaration(node) {
        if (node.source.value !== "sonner") return;
        for (const specifier of node.specifiers) {
          if (
            specifier.type === "ImportSpecifier" &&
            specifier.imported.name === "toast"
          ) {
            toastNames.add(specifier.local.name);
          }
        }
      },
      MemberExpression(node) {
        if (
          node.object.type === "Identifier" &&
          toastNames.has(node.object.name) &&
          !node.computed &&
          node.property.name === "success"
        ) {
          context.report({ node, messageId: "noSuccessToast" });
        }
      },
    };
  },
};
