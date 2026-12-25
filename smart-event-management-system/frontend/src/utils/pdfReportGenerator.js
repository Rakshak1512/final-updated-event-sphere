import jsPDF from "jspdf";
import autoTable from "jspdf-autotable";
import { formatDate } from "./format.js";
import { slugifyFilename } from "./exportUtils.js";
import { downloadBlobOrFile } from "./fileDownload.js";

// Helper to reliably trigger cross-device download or mobile native save
const saveDoc = async (doc, filename) => {
  try {
    const blob = doc.output("blob");
    await downloadBlobOrFile(blob, filename, "application/pdf");
  } catch (err) {
    console.warn("Universal PDF download/share fallback to doc.save:", err);
    try {
      doc.save(filename);
    } catch (saveErr) {
      console.error("doc.save also failed:", saveErr);
      throw saveErr;
    }
  }
  return doc;
};

// Helper to format safe filenames
const getPdfFilename = (eventTitle, reportType) => {
  const cleanTitle = (eventTitle || "Event").replace(/[^a-zA-Z0-9_-]/g, "_").substring(0, 30);
  return `EventSphere_${cleanTitle}_${reportType}.pdf`;
};

let cachedLogoPromise = null;

/**
 * Load and cache EventSphere brand logo as a PNG data URL for unified PDF headers.
 */
export const getEventSphereLogoDataUrl = () => {
  if (typeof window === "undefined") return Promise.resolve(null);
  if (cachedLogoPromise) return cachedLogoPromise;

  cachedLogoPromise = (async () => {
    for (const url of ["/eventsphere-logo-master.png", "/apple-touch-icon.png"]) {
      try {
        const res = await fetch(url);
        if (!res.ok) continue;
        const blob = await res.blob();
        const dataUrl = await new Promise((resolve, reject) => {
          const reader = new FileReader();
          reader.onloadend = () => resolve(reader.result);
          reader.onerror = reject;
          reader.readAsDataURL(blob);
        });
        if (typeof dataUrl === "string" && dataUrl.startsWith("data:image/")) {
          return dataUrl;
        }
      } catch {
        // Try next logo candidate
      }
    }
    return null;
  })();

  return cachedLogoPromise;
};

/**
 * Unified EventSphere Report Header (matches institutional ReportLab PDFs):
 * - Top indigo accent bar (#6366f1)
 * - Left EventSphere emblem logo
 * - EVENTSPHERE • <subtitle> in #4f46e5, bold dark title in #1e1b4b, timestamp & status
 * - Bottom indigo divider line
 */
export const drawUnifiedHeader = (doc, { title = "EventSphere Report", subtitle = "Institutional Campus Report", statusText = "OFFICIAL REPORT", logoDataUrl = null }) => {
  const pageWidth = doc.internal.pageSize.getWidth();

  // Top accent bar
  doc.setDrawColor(99, 102, 241); // #6366f1
  doc.setLineWidth(0.75);
  doc.line(14, 9, pageWidth - 14, 9);

  let textStartX = 14;
  if (logoDataUrl) {
    try {
      doc.addImage(logoDataUrl, "PNG", 14, 12.5, 19, 19);
      textStartX = 37;
    } catch {
      textStartX = 14;
    }
  }

  // Brand line
  doc.setFont("helvetica", "bold");
  doc.setFontSize(10.5);
  doc.setTextColor(79, 70, 229); // #4f46e5
  doc.text(`EVENTSPHERE  •  ${String(subtitle || "Institutional Report")}`.substring(0, 95), textStartX, 17);

  // Main Title
  doc.setFont("helvetica", "bold");
  doc.setFontSize(17);
  doc.setTextColor(30, 27, 75); // #1e1b4b
  doc.text(String(title || "REPORT").toUpperCase().substring(0, 60), textStartX, 24.5);

  // Timestamp + Status
  const utcStr = new Date().toISOString().replace("T", " ").substring(0, 19) + " UTC";
  doc.setFont("helvetica", "bold");
  doc.setFontSize(8.5);
  doc.setTextColor(15, 23, 42);
  doc.text(`Generated: ${utcStr}  •  Status: ${String(statusText || "OFFICIAL").toUpperCase()}`, textStartX, 30.5);

  // Bottom divider
  doc.setDrawColor(99, 102, 241);
  doc.setLineWidth(0.55);
  doc.line(14, 34, pageWidth - 14, 34);

  return 39;
};

// Common header drawer for event-scoped PDF documents
const drawHeader = async (doc, title, subtitle, event) => {
  const pageWidth = doc.internal.pageSize.getWidth();
  const logoDataUrl = await getEventSphereLogoDataUrl();
  let y = drawUnifiedHeader(doc, {
    title: event?.title ? `${event.title} — ${title}` : title,
    subtitle: subtitle || "Institutional Event Report",
    statusText: event?.status || "OFFICIAL REPORT",
    logoDataUrl,
  });

  // Event Details Box
  doc.setFontSize(9);
  doc.setTextColor(51, 65, 85);

  doc.setFillColor(248, 250, 252);
  doc.setDrawColor(226, 232, 240);
  doc.roundedRect(14, y, pageWidth - 28, 20, 3, 3, "FD");

  doc.setFont("helvetica", "bold");
  doc.text("Event:", 18, y + 7);
  doc.setFont("helvetica", "normal");
  doc.text(String(event?.title || "Event"), 32, y + 7);

  doc.setFont("helvetica", "bold");
  doc.text("Category:", 18, y + 14);
  doc.setFont("helvetica", "normal");
  doc.text(String(event?.category || "General"), 35, y + 14);

  const col2X = pageWidth / 2 - 20;
  doc.setFont("helvetica", "bold");
  doc.text("Date & Time:", col2X, y + 7);
  doc.setFont("helvetica", "normal");
  const timeStr = event?.event_time ? ` at ${event.event_time}` : "";
  doc.text(`${formatDate(event?.event_date)}${timeStr}`, col2X + 22, y + 7);

  doc.setFont("helvetica", "bold");
  doc.text("Venue:", col2X, y + 14);
  doc.setFont("helvetica", "normal");
  doc.text(String(event?.venue || "Venue"), col2X + 14, y + 14);

  const col3X = (pageWidth * 3) / 4 - 10;
  doc.setFont("helvetica", "bold");
  doc.text("Report:", col3X, y + 7);
  doc.setFont("helvetica", "normal");
  doc.text(String(title || "Report").substring(0, 24), col3X + 15, y + 7);

  doc.setFont("helvetica", "bold");
  doc.text("Scope:", col3X, y + 14);
  doc.setFont("helvetica", "normal");
  doc.text("Official Roster", col3X + 14, y + 14);

  return y + 25;
};

// Add page numbering footer
const addPageNumbers = (doc) => {
  const pageCount = doc.internal.getNumberOfPages();
  for (let i = 1; i <= pageCount; i++) {
    doc.setPage(i);
    const pageWidth = doc.internal.pageSize.getWidth();
    const pageHeight = doc.internal.pageSize.getHeight();

    doc.setDrawColor(226, 232, 240);
    doc.setLineWidth(0.5);
    doc.line(14, pageHeight - 12, pageWidth - 14, pageHeight - 12);

    doc.setFont("helvetica", "normal");
    doc.setFontSize(8);
    doc.setTextColor(148, 163, 184);
    doc.text("EventSphere · Confidential & Official Roster", 14, pageHeight - 7);
    doc.text(`Page ${i} of ${pageCount}`, pageWidth - 14, pageHeight - 7, { align: "right" });
  }
};

/**
 * 1. REGISTRATION REPORT PDF (ONLY APPROVED STUDENTS)
 */
export const generateRegistrationReportPDF = async ({ event, registrations, statusFilter = "active" }) => {
  // Filter registrations based on statusFilter ("active" by default, or "approved", "all")
  const targetList = (registrations || []).filter((r) => {
    const st = String(r.status || "").toLowerCase();
    if (statusFilter === "approved") {
      return st === "approved" || st === "attended" || st === "completed" || Boolean(r.checked_in_at);
    }
    if (statusFilter === "all") return true;
    // Default "active": exclude cancelled
    return st !== "cancelled";
  });

  const totalCount = targetList.length;
  const approvedCount = targetList.filter(
    (r) => r.status === "approved" || r.status === "attended" || r.status === "completed"
  ).length;
  const attendedCount = targetList.filter(
    (r) => r.status === "attended" || r.status === "completed" || Boolean(r.checked_in_at)
  ).length;
  const pendingCount = targetList.filter(
    (r) => r.status === "registered" || r.status === "pending"
  ).length;

  const doc = new jsPDF({ orientation: "landscape", unit: "mm", format: "a4" });
  const startY = await drawHeader(doc, "Registration Report", "Official Event Registrations Roster", event);

  // Summary Metrics Bar
  const pageWidth = doc.internal.pageSize.getWidth();
  doc.setFillColor(243, 232, 255); // Light purple
  doc.setDrawColor(192, 132, 252);
  doc.roundedRect(14, startY, pageWidth - 28, 12, 2, 2, "FD");

  doc.setFontSize(9);
  doc.setFont("helvetica", "bold");
  doc.setTextColor(107, 33, 168);
  doc.text(`Total Registrations: ${totalCount}`, 20, startY + 8);
  doc.setTextColor(79, 70, 229); // Indigo
  doc.text(`Approved: ${approvedCount}`, pageWidth / 4 + 10, startY + 8);
  doc.setTextColor(22, 101, 52); // Green
  doc.text(`Attended: ${attendedCount}`, pageWidth / 2 + 10, startY + 8);
  doc.setTextColor(154, 52, 18); // Amber
  doc.text(`Pending/Registered: ${pendingCount}`, (pageWidth * 3) / 4 + 5, startY + 8);

  // Table Data
  const tableHeaders = [
    [
      "S.No",
      "Student Name",
      "Register No",
      "Email Address",
      "Branch / Dept",
      "Class / Sem",
      "Registration Date",
      "Ticket Code",
      "Status",
      "Attendance",
    ],
  ];

  const tableBody = targetList.map((r, index) => {
    const isAttended =
      r.status === "attended" || r.status === "completed" || Boolean(r.checked_in_at);
    const statusText = String(r.status || "registered").toUpperCase();

    return [
      index + 1,
      r.student?.name || `Student #${r.student_id}`,
      r.student?.registration_number || "N/A",
      r.student?.email || "N/A",
      r.student?.department || "General",
      r.student?.semester ? `Sem ${r.student.semester}` : "N/A",
      formatDate(r.registered_at),
      r.ticket_code || "N/A",
      statusText,
      isAttended ? "Attended" : "Not Attended",
    ];
  });

  autoTable(doc, {
    head: tableHeaders,
    body: tableBody.length > 0 ? tableBody : [
      [
        {
          content: "No student registrations recorded for this event yet.",
          colSpan: 10,
          styles: { halign: "center", fontStyle: "italic", textColor: [100, 116, 139] },
        },
      ],
    ],
    startY: startY + 16,
    margin: { left: 14, right: 14 },
    theme: "grid",
    headStyles: {
      fillColor: [79, 70, 229],
      textColor: [255, 255, 255],
      fontStyle: "bold",
      fontSize: 8.5,
      halign: "center",
    },
    bodyStyles: {
      fontSize: 8,
      textColor: [30, 41, 59],
      valign: "middle",
    },
    columnStyles: {
      0: { cellWidth: 12, halign: "center" },
      1: { cellWidth: 38 },
      2: { cellWidth: 26, halign: "center", fontStyle: "bold" },
      3: { cellWidth: 44 },
      4: { cellWidth: 28 },
      5: { cellWidth: 20, halign: "center" },
      6: { cellWidth: 26, halign: "center" },
      7: { cellWidth: 26, halign: "center" },
      8: { cellWidth: 24, halign: "center", fontStyle: "bold" },
      9: { cellWidth: 22, halign: "center" },
    },
    alternateRowStyles: {
      fillColor: [248, 250, 252],
    },
    didParseCell: function (data) {
      if (data.section === "body" && data.column.index === 9) {
        if (data.cell.raw === "Attended") {
          data.cell.styles.textColor = [22, 101, 52];
          data.cell.styles.fontStyle = "bold";
        } else {
          data.cell.styles.textColor = [156, 163, 175];
        }
      }
      if (data.section === "body" && data.column.index === 8) {
        if (data.cell.raw === "APPROVED" || data.cell.raw === "ATTENDED") {
          data.cell.styles.textColor = [22, 101, 52];
        } else if (data.cell.raw === "CANCELLED") {
          data.cell.styles.textColor = [220, 38, 38];
        } else {
          data.cell.styles.textColor = [180, 83, 9];
        }
      }
    },
  });

  addPageNumbers(doc);
  const safeName = getPdfFilename(event?.title, "Registration_Report");
  return saveDoc(doc, safeName);
};

/**
 * 2. ATTENDANCE REPORT PDF (ONLY ATTENDED APPROVED STUDENTS)
 */
export const generateAttendanceReportPDF = async ({ event, registrations }) => {
  // Only students confirmed present via volunteer QR scan
  const attendedOnly = (registrations || []).filter(
    (r) =>
      r.status === "attended" ||
      r.status === "completed" ||
      Boolean(r.checked_in_at)
  );

  const doc = new jsPDF({ orientation: "landscape", unit: "mm", format: "a4" });
  const startY = await drawHeader(doc, "Attendance Report", "Official Verified Attendees", event);

  const pageWidth = doc.internal.pageSize.getWidth();
  doc.setFillColor(220, 252, 231); // Light green
  doc.setDrawColor(134, 239, 172);
  doc.roundedRect(14, startY, pageWidth - 28, 12, 2, 2, "FD");

  doc.setFontSize(9.5);
  doc.setFont("helvetica", "bold");
  doc.setTextColor(22, 101, 52);
  doc.text(`Total Verified Attendees: ${attendedOnly.length} Students`, 20, startY + 8);
  doc.text(`Attendance Status: Confirmed Present`, pageWidth - 80, startY + 8);

  const tableHeaders = [
    [
      "S.No",
      "Student Name",
      "Register No",
      "Email Address",
      "Branch / Dept",
      "Class / Sem",
      "Attendance Timestamp",
      "Verified By",
      "Ticket Code",
      "Status",
    ],
  ];

  const tableBody = attendedOnly.map((r, index) => {
    return [
      index + 1,
      r.student?.name || `Student #${r.student_id}`,
      r.student?.registration_number || "N/A",
      r.student?.email || "N/A",
      r.student?.department || "General",
      r.student?.semester ? `Sem ${r.student.semester}` : "N/A",
      r.checked_in_at ? formatDate(r.checked_in_at) : "Confirmed",
      r.checked_in_by || "Volunteer Desk",
      r.ticket_code || "N/A",
      "Attended",
    ];
  });

  autoTable(doc, {
    head: tableHeaders,
    body: tableBody,
    startY: startY + 16,
    margin: { left: 14, right: 14 },
    theme: "grid",
    headStyles: {
      fillColor: [16, 185, 129], // Emerald green #10b981
      textColor: [255, 255, 255],
      fontStyle: "bold",
      fontSize: 8.5,
      halign: "center",
    },
    bodyStyles: {
      fontSize: 8,
      textColor: [30, 41, 59],
      valign: "middle",
    },
    columnStyles: {
      0: { cellWidth: 12, halign: "center" },
      1: { cellWidth: 38 },
      2: { cellWidth: 26, halign: "center", fontStyle: "bold" },
      3: { cellWidth: 44 },
      4: { cellWidth: 30 },
      5: { cellWidth: 20, halign: "center" },
      6: { cellWidth: 32, halign: "center" },
      7: { cellWidth: 30 },
      8: { cellWidth: 24, halign: "center" },
      9: { cellWidth: 20, halign: "center", fontStyle: "bold", textColor: [22, 101, 52] },
    },
    alternateRowStyles: {
      fillColor: [248, 250, 252],
    },
  });

  addPageNumbers(doc);
  const safeName = getPdfFilename(event?.title, "Attendance_Report");
  return saveDoc(doc, safeName);
};

/**
 * 3. RESULTS REPORT PDF (DECLARED STANDINGS)
 */
export const generateResultsReportPDF = async ({ event, results }) => {
  const doc = new jsPDF({ orientation: "portrait", unit: "mm", format: "a4" });
  const startY = await drawHeader(doc, "Results & Standings", "Official Event Standings", event);

  const tableHeaders = [
    [
      "S.No",
      "Award / Standing",
      "Student Name",
      "Register No",
      "Branch",
      "Class",
      "Score / Remarks",
      "Certificate",
    ],
  ];

  const tableBody = (results || []).map((res, index) => {
    return [
      index + 1,
      res.position || "Winner",
      res.student_name || "Student",
      res.registration_number || "N/A",
      res.student_department || "N/A",
      res.student_semester ? `Sem ${res.student_semester}` : "—",
      res.score_or_remarks || "—",
      res.certificate_id ? `Issued (ESP-${res.certificate_id})` : "Not Uploaded",
    ];
  });

  autoTable(doc, {
    head: tableHeaders,
    body: tableBody,
    startY: startY + 8,
    margin: { left: 14, right: 14 },
    theme: "grid",
    headStyles: {
      fillColor: [139, 92, 246], // Purple
      textColor: [255, 255, 255],
      fontStyle: "bold",
      fontSize: 8.5,
      halign: "center",
    },
    bodyStyles: {
      fontSize: 8,
      textColor: [30, 41, 59],
      valign: "middle",
    },
    columnStyles: {
      0: { cellWidth: 10, halign: "center" },
      1: { cellWidth: 34, fontStyle: "bold" },
      2: { cellWidth: 32 },
      3: { cellWidth: 22, halign: "center", fontStyle: "bold" },
      4: { cellWidth: 22 },
      5: { cellWidth: 16, halign: "center" },
      6: { cellWidth: 24 },
      7: { cellWidth: 22, halign: "center" },
    },
    alternateRowStyles: {
      fillColor: [248, 250, 252],
    },
  });

  addPageNumbers(doc);
  const safeName = getPdfFilename(event?.title, "Results");
  return saveDoc(doc, safeName);
};

/**
 * 4. WINNERS REPORT PDF
 */
export const generateWinnersReportPDF = async ({ event, results }) => {
  const doc = new jsPDF({ orientation: "portrait", unit: "mm", format: "a4" });
  const startY = await drawHeader(doc, "Official Winners Roster", "Campus Award Winners", event);

  const tableHeaders = [
    [
      "Position",
      "Student Name",
      "Register No",
      "Department",
      "Event Title",
      "Certificate ID",
    ],
  ];

  const tableBody = (results || []).map((res) => {
    return [
      res.position || "Winner",
      res.student_name || "Student",
      res.registration_number || "N/A",
      res.student_department || "General",
      event?.title || "Event",
      res.certificate_id ? `ESP-${res.certificate_id}` : "Pending",
    ];
  });

  autoTable(doc, {
    head: tableHeaders,
    body: tableBody,
    startY: startY + 8,
    margin: { left: 14, right: 14 },
    theme: "grid",
    headStyles: {
      fillColor: [245, 158, 11], // Amber gold
      textColor: [255, 255, 255],
      fontStyle: "bold",
      fontSize: 9,
      halign: "center",
    },
    bodyStyles: {
      fontSize: 8.5,
      textColor: [30, 41, 59],
      valign: "middle",
    },
    columnStyles: {
      0: { cellWidth: 36, fontStyle: "bold" },
      1: { cellWidth: 40 },
      2: { cellWidth: 28, halign: "center", fontStyle: "bold" },
      3: { cellWidth: 30 },
      4: { cellWidth: 32 },
      5: { cellWidth: 24, halign: "center" },
    },
    alternateRowStyles: {
      fillColor: [254, 252, 232],
    },
  });

  addPageNumbers(doc);
  const safeName = getPdfFilename(event?.title, "Winners");
  return saveDoc(doc, safeName);
};

/**
 * 5. UNIVERSAL CONFIGURABLE REPORT PDF GENERATOR
 * Supports custom title, subtitle, date range, filters, column selection,
 * sorting, summary metrics cards, repeated multi-page headers, and selectable text.
 */
export const generateCustomReportPDF = async ({
  title = "EventSphere Report",
  subtitle = "Official Campus Report",
  event = null,
  metadata = [], // Array of { label: string, value: string }
  headers = [],  // Array of column header strings
  rows = [],     // 2D Array of table values
  orientation = "landscape",
  includeSummary = true,
  summaryCards = [], // Array of { label: string, value: string|number, color?: [r,g,b] }
  filename = null,
  returnDoc = false,
}) => {
  const doc = new jsPDF({
    orientation: orientation || "landscape",
    unit: "mm",
    format: "a4",
  });

  const pageWidth = doc.internal.pageSize.getWidth();
  const logoDataUrl = await getEventSphereLogoDataUrl();
  let currentY = drawUnifiedHeader(doc, {
    title,
    subtitle,
    statusText: `${rows.length} RECORDS`,
    logoDataUrl,
  });

  // Metadata Details Card
  const metaBoxHeight = metadata && metadata.length > 3 ? 24 : 18;
  doc.setFillColor(248, 250, 252);
  doc.setDrawColor(226, 232, 240);
  doc.roundedRect(14, currentY, pageWidth - 28, metaBoxHeight, 3, 3, "FD");

  doc.setFontSize(8.5);
  doc.setTextColor(51, 65, 85);

  const nowFormatted = new Date().toLocaleDateString("en-US", {
    month: "short",
    day: "numeric",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });

  const allMeta = [
    { label: "Report Type", value: subtitle || "Official System Report" },
    ...(event?.title ? [{ label: "Event", value: event.title }] : []),
    ...metadata,
    { label: "Generated", value: nowFormatted },
    { label: "Total Records", value: `${rows.length} rows` },
  ];

  // Render metadata items in grid
  const cols = orientation === "landscape" ? 4 : 3;
  const colWidth = (pageWidth - 36) / cols;
  allMeta.slice(0, 8).forEach((item, idx) => {
    const colIdx = idx % cols;
    const rowIdx = Math.floor(idx / cols);
    const xPos = 18 + colIdx * colWidth;
    const yPos = currentY + 7 + rowIdx * 8;

    doc.setFont("helvetica", "bold");
    doc.text(`${item.label}:`, xPos, yPos);
    doc.setFont("helvetica", "normal");
    const valStr = String(item.value || "N/A");
    doc.text(valStr.length > 28 ? valStr.substring(0, 26) + "..." : valStr, xPos + 22, yPos);
  });

  currentY += metaBoxHeight + 6;

  // Summary Metrics Bar
  if (includeSummary && summaryCards && summaryCards.length > 0) {
    const summaryHeight = 12;
    doc.setFillColor(243, 232, 255);
    doc.setDrawColor(192, 132, 252);
    doc.roundedRect(14, currentY, pageWidth - 28, summaryHeight, 2, 2, "FD");

    const cardSpacing = (pageWidth - 36) / summaryCards.length;
    summaryCards.forEach((c, i) => {
      const cardX = 20 + i * cardSpacing;
      doc.setFontSize(9);
      doc.setFont("helvetica", "bold");
      const textColor = c.color || [107, 33, 168];
      doc.setTextColor(textColor[0], textColor[1], textColor[2]);
      doc.text(`${c.label}: ${c.value}`, cardX, currentY + 8);
    });

    currentY += summaryHeight + 6;
  }

  // Table Data with multi-page repeated header
  const tableData =
    rows && rows.length > 0
      ? rows
      : [
          [
            {
              content: "No records found matching the specified criteria.",
              colSpan: Math.max(1, headers.length),
              styles: { halign: "center", fontStyle: "italic", textColor: [100, 116, 139] },
            },
          ],
        ];

  autoTable(doc, {
    head: [headers],
    body: tableData,
    startY: currentY,
    margin: { left: 14, right: 14, bottom: 18 },
    showHead: "everyPage",
    theme: "grid",
    headStyles: {
      fillColor: [79, 70, 229],
      textColor: [255, 255, 255],
      fontStyle: "bold",
      fontSize: orientation === "landscape" ? 8 : 7.5,
      halign: "center",
      valign: "middle",
    },
    bodyStyles: {
      fontSize: orientation === "landscape" ? 8 : 7.5,
      textColor: [30, 41, 59],
      valign: "middle",
    },
    alternateRowStyles: {
      fillColor: [248, 250, 252],
    },
  });

  addPageNumbers(doc);

  if (returnDoc) {
    return doc;
  }

  const safeName =
    filename ||
    `EventSphere_${(title || "Report").replace(/[^a-zA-Z0-9_-]/g, "_")}_${new Date().toISOString().split("T")[0]}.pdf`;
  return saveDoc(doc, safeName);
};

/**
 * 6. VOLUNTEER ATTENDANCE / SCANS LOG PDF
 */
export const generateVolunteerScansPDF = ({ scans = [], volunteerName = "Volunteer", volunteerId = "", eventTitle = null }) => {
  const headers = [
    "S.No",
    "Student Name",
    "Register No",
    "Event Title",
    "Verified Time",
    "Status",
    "Verified By",
  ];

  const rows = (scans || []).map((s, idx) => [
    idx + 1,
    s.student_name || "Student",
    s.registration_number || "N/A",
    s.event_title || eventTitle || "Campus Event",
    s.checked_in_at ? formatDate(s.checked_in_at) : "Verified Present",
    "Present",
    s.checked_in_by || volunteerName,
  ]);

  return generateCustomReportPDF({
    title: "Volunteer Attendance & Scan Report",
    subtitle: `Volunteer Desk #${volunteerId || "Staff"} · Attendance Verification`,
    metadata: [
      { label: "Volunteer", value: volunteerName },
      ...(eventTitle ? [{ label: "Target Event", value: eventTitle }] : []),
    ],
    headers,
    rows,
    orientation: "portrait",
    includeSummary: true,
    summaryCards: [
      { label: "Total Scans Logged", value: scans.length, color: [22, 101, 52] },
      { label: "Status", value: "Verified Present", color: [79, 70, 229] },
    ],
    filename: `EventSphere_Volunteer_Scans_${new Date().toISOString().split("T")[0]}.pdf`,
  });
};

