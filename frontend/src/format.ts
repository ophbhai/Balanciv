import type { MoneyValue, SourceRef } from "./api";

export function groupDecimalString(value: string, indian = false): string {
  const negative = value.startsWith("-");
  const unsigned = negative ? value.slice(1) : value;
  const parts = unsigned.split(".", 2);
  const integerPart = parts[0] ?? "0";
  const fractionPart = parts[1];
  let groupedInteger: string;

  if (indian && integerPart.length > 3) {
    const head = integerPart.slice(0, -3);
    const tail = integerPart.slice(-3);
    groupedInteger = `${head.replace(/\B(?=(\d{2})+(?!\d))/g, ",")},${tail}`;
  } else {
    groupedInteger = integerPart.replace(/\B(?=(\d{3})+(?!\d))/g, ",");
  }

  const sign = negative ? "−" : "";
  return fractionPart === undefined
    ? `${sign}${groupedInteger}`
    : `${sign}${groupedInteger}.${fractionPart}`;
}

function shiftDecimalString(value: string, places: number): string {
  const negative = value.startsWith("-");
  const unsigned = negative ? value.slice(1) : value;
  const [whole = "0", fraction = ""] = unsigned.split(".", 2);
  const digits = `${whole || "0"}${fraction}`;
  const decimalPosition = (whole || "0").length + places;
  let shifted: string;

  if (decimalPosition <= 0) {
    shifted = `0.${"0".repeat(-decimalPosition)}${digits}`;
  } else if (decimalPosition >= digits.length) {
    shifted = `${digits}${"0".repeat(decimalPosition - digits.length)}`;
  } else {
    shifted = `${digits.slice(0, decimalPosition)}.${digits.slice(decimalPosition)}`;
  }

  const [shiftedWhole = "0", shiftedFraction = ""] = shifted.split(".", 2);
  const normalizedWhole = shiftedWhole.replace(/^0+(?=\d)/, "") || "0";
  return `${negative ? "-" : ""}${normalizedWhole}${shiftedFraction ? `.${shiftedFraction}` : ""}`;
}

function incrementDecimalDigits(digits: string): string {
  const incrementedDigits = [...digits];
  const nextDigit: Record<string, string> = {
    "0": "1", "1": "2", "2": "3", "3": "4", "4": "5",
    "5": "6", "6": "7", "7": "8", "8": "9",
  };

  for (let index = incrementedDigits.length - 1; index >= 0; index -= 1) {
    const digit = incrementedDigits[index] ?? "0";
    if (digit === "9") {
      incrementedDigits[index] = "0";
    } else {
      incrementedDigits[index] = nextDigit[digit] ?? digit;
      return incrementedDigits.join("");
    }
  }

  return `1${incrementedDigits.join("")}`;
}

function roundDecimalString(value: string, decimalPlaces: number): string {
  const negative = value.startsWith("-");
  const unsigned = negative ? value.slice(1) : value;
  const [whole = "0", fraction = ""] = unsigned.split(".", 2);
  const keptFraction = fraction.padEnd(decimalPlaces, "0").slice(0, decimalPlaces);
  let roundedDigits = `${whole || "0"}${keptFraction}`.padStart(decimalPlaces + 1, "0");
  const firstDiscardedDigit = fraction[decimalPlaces] ?? "0";

  if (firstDiscardedDigit >= "5" && firstDiscardedDigit <= "9") {
    roundedDigits = incrementDecimalDigits(roundedDigits);
  }

  const resultWhole = roundedDigits.slice(0, -decimalPlaces).replace(/^0+(?=\d)/, "") || "0";
  const resultFraction = roundedDigits.slice(-decimalPlaces);
  const isZero = !/[1-9]/.test(roundedDigits);
  const sign = negative && !isZero ? "−" : "";
  return `${sign}${resultWhole}.${resultFraction}`;
}

export function formatRatioValue(value: string, unit: "%" | "x"): string {
  const displayValue = unit === "%" ? shiftDecimalString(value, 2) : value;
  return `${groupDecimalString(roundDecimalString(displayValue, 2))}${unit}`;
}

export function formatMoney(value: MoneyValue | null, indian = false): string {
  if (value === null) return "—";
  return `${value.currency} ${groupDecimalString(value.amount, indian)}`;
}

export function sourceLocation(source: SourceRef): string {
  const locationParts: string[] = [];
  if (source.sheet !== null && source.cell !== null) {
    locationParts.push(`${source.sheet}!${source.cell}`);
  } else if (source.sheet !== null) {
    locationParts.push(source.sheet);
  } else if (source.cell !== null) {
    locationParts.push(source.cell);
  }
  if (source.row !== null) locationParts.push(`row ${source.row}`);
  if (source.page !== null) locationParts.push(`page ${source.page}`);
  return locationParts.length > 0
    ? `${source.file_name} · ${locationParts.join(" · ")}`
    : source.file_name;
}

export function frameworkLabel(framework: string): string {
  if (framework === "IND_AS_SCH_III") return "Ind AS · Schedule III";
  if (framework === "US_GAAP") return "US GAAP";
  if (framework === "IFRS") return "IFRS";
  return framework;
}

export function statementLabel(statementType: string): string {
  if (statementType === "PROFIT_AND_LOSS") return "Profit & Loss";
  if (statementType === "BALANCE_SHEET") return "Balance Sheet";
  return "Cash Flow";
}

export function shortDate(value: string): string {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return new Intl.DateTimeFormat(undefined, { month: "short", day: "numeric" }).format(date);
}
