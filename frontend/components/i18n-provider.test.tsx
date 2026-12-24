import { describe, it, expect, beforeEach, afterEach, vi } from "vitest";
import { StrictMode } from "react";
import { render, screen, act, cleanup } from "@testing-library/react";
import { I18nProvider, useI18n } from "./i18n-provider";

beforeEach(() => {
  window.localStorage.clear();
  document.documentElement.lang = "ja";
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  window.localStorage.clear();
  document.documentElement.lang = "ja";
});

function TestConsumer() {
  const { language, t, setLanguage } = useI18n();
  return (
    <div>
      <span data-testid="lang">{language}</span>
      <span data-testid="translated">{t("日本語", "English")}</span>
      <button type="button" onClick={() => setLanguage("en")}>Switch to EN</button>
      <button type="button" onClick={() => setLanguage("ja")}>Switch to JA</button>
    </div>
  );
}

describe("I18nProvider", () => {
  it("defaults to Japanese", () => {
    render(
      <I18nProvider>
        <TestConsumer />
      </I18nProvider>,
    );
    expect(screen.getByTestId("lang").textContent).toBe("ja");
    expect(screen.getByTestId("translated").textContent).toBe("日本語");
  });

  it("switches language to English", async () => {
    render(
      <I18nProvider>
        <TestConsumer />
      </I18nProvider>,
    );
    await act(async () => {
      screen.getByText("Switch to EN").click();
    });
    expect(screen.getByTestId("lang").textContent).toBe("en");
    expect(screen.getByTestId("translated").textContent).toBe("English");
  });

  it("persists language to localStorage", async () => {
    render(
      <I18nProvider>
        <TestConsumer />
      </I18nProvider>,
    );
    await act(async () => {
      screen.getByText("Switch to EN").click();
    });
    expect(window.localStorage.getItem("veritas_language")).toBe("en");
  });
});

describe("useI18n outside provider", () => {
  it("uses default context values", () => {
    render(<TestConsumer />);
    expect(screen.getByTestId("lang").textContent).toBe("ja");
  });
});


describe("I18n persistence boundaries", () => {
  it("restores stored English without writing during initialization", () => {
    window.localStorage.setItem("veritas_language", "en");
    const write = vi.spyOn(Storage.prototype, "setItem");

    render(
      <I18nProvider>
        <TestConsumer />
      </I18nProvider>,
    );

    expect(write).not.toHaveBeenCalled();
    expect(screen.getByTestId("lang").textContent).toBe("en");
    expect(screen.getByTestId("translated").textContent).toBe("English");
    expect(window.localStorage.getItem("veritas_language")).toBe("en");
    expect(document.documentElement.lang).toBe("en");
  });

  it("uses Japanese without creating an unsolicited stored preference", () => {
    const write = vi.spyOn(Storage.prototype, "setItem");

    render(
      <I18nProvider>
        <TestConsumer />
      </I18nProvider>,
    );

    expect(write).not.toHaveBeenCalled();
    expect(screen.getByTestId("lang").textContent).toBe("ja");
    expect(window.localStorage.getItem("veritas_language")).toBeNull();
    expect(document.documentElement.lang).toBe("ja");
  });

  it("synchronizes an external storage event without writing it back", () => {
    render(
      <I18nProvider>
        <TestConsumer />
      </I18nProvider>,
    );

    window.localStorage.setItem("veritas_language", "en");
    const write = vi.spyOn(Storage.prototype, "setItem");

    act(() => {
      window.dispatchEvent(new StorageEvent("storage", {
        key: "veritas_language",
        newValue: "en",
        storageArea: window.localStorage,
      }));
    });

    expect(write).not.toHaveBeenCalled();
    expect(screen.getByTestId("lang").textContent).toBe("en");
    expect(document.documentElement.lang).toBe("en");
  });

  it("preserves stored English during StrictMode initialization", () => {
    window.localStorage.setItem("veritas_language", "en");
    const write = vi.spyOn(Storage.prototype, "setItem");

    render(
      <StrictMode>
        <I18nProvider>
          <TestConsumer />
        </I18nProvider>
      </StrictMode>,
    );

    expect(write).not.toHaveBeenCalled();
    expect(screen.getByTestId("lang").textContent).toBe("en");
    expect(window.localStorage.getItem("veritas_language")).toBe("en");
  });

  it("keeps language switching functional when storage is unavailable", () => {
    vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => {
      throw new Error("storage unavailable");
    });

    vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
      throw new Error("storage unavailable");
    });

    render(
      <I18nProvider>
        <TestConsumer />
      </I18nProvider>,
    );

    expect(screen.getByTestId("lang").textContent).toBe("ja");

    act(() => {
      screen.getByText("Switch to EN").click();
    });

    expect(screen.getByTestId("lang").textContent).toBe("en");
    expect(document.documentElement.lang).toBe("en");

    act(() => {
      screen.getByText("Switch to JA").click();
    });

    expect(screen.getByTestId("lang").textContent).toBe("ja");
    expect(document.documentElement.lang).toBe("ja");
  });
});
