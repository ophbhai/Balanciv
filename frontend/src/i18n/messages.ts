export type SupportedLocale = "en" | "hi";

export interface UiMessages {
  appTitle: string;
  quarantineTitle: string;
  chooseReader: string;
  openGridRescue: string;
  passwordProtectedNotice: string;
  downloadSupportBundle: string;
  retry: string;
}

export const UI_MESSAGES: Record<SupportedLocale, UiMessages> = {
  en: {
    appTitle: "Balanciv",
    quarantineTitle: "File Quarantined",
    chooseReader: "Choose a reader",
    openGridRescue: "Open Grid Rescue",
    passwordProtectedNotice: "This file is password-protected. Passwords are never stored.",
    downloadSupportBundle: "Export redacted support bundle",
    retry: "Retry",
  },
  hi: {
    appTitle: "बैलेंसिव",
    quarantineTitle: "फ़ाइल क्वारंटाइन की गई",
    chooseReader: "रीडर चुनें",
    openGridRescue: "ग्रिड रेस्क्यू खोलें",
    passwordProtectedNotice: "यह फ़ाइल पासवर्ड-सुरक्षित है। पासवर्ड कभी सहेजे नहीं जाते।",
    downloadSupportBundle: "संशोधित सहायता बंडल निर्यात करें",
    retry: "पुनः प्रयास करें",
  },
};

export function findMissingLocaleKeys(
  base: Record<string, string>,
  target: Record<string, string>,
): string[] {
  return Object.keys(base).filter((k) => !(k in target));
}

export function formatIndianDisplay(rawAmountString: string): string {
  const trimmed = rawAmountString.trim();
  const negative = trimmed.startsWith("-");
  const unsigned = negative ? trimmed.slice(1) : trimmed;
  const parts = unsigned.split(".");
  const whole = parts[0] ?? "0";
  const frac = parts[1] ?? "00";
  if (whole.length <= 3) {
    return `${negative ? "-" : ""}${whole}.${frac}`;
  }
  const tail = whole.slice(-3);
  let head = whole.slice(0, -3);
  const groups: string[] = [];
  while (head.length > 2) {
    groups.unshift(head.slice(-2));
    head = head.slice(0, -2);
  }
  if (head.length > 0) {
    groups.unshift(head);
  }
  return `${negative ? "-" : ""}${groups.join(",")},${tail}.${frac}`;
}
