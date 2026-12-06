import js from "@eslint/js";
import prettier from "eslint-config-prettier";
import vue from "eslint-plugin-vue";
import tseslint from "typescript-eslint";

export default tseslint.config(
  { ignores: ["node_modules", "src/api/schema.d.ts"] },
  js.configs.recommended,
  ...tseslint.configs.recommended,
  ...vue.configs["flat/recommended"],
  {
    files: ["**/*.vue"],
    languageOptions: { parserOptions: { parser: tseslint.parser } },
  },
  {
    rules: {
      "vue/multi-word-component-names": "off",
      "vue/no-v-html": "off",
      // 类型检查已覆盖未定义变量（含浏览器全局对象）
      "no-undef": "off",
    },
  },
  {
    // 测试里就地定义桩组件（路由占位、对话框替身）是常规写法，不拆成单独文件
    files: ["**/*.test.ts"],
    rules: { "vue/one-component-per-file": "off" },
  },
  prettier,
);
