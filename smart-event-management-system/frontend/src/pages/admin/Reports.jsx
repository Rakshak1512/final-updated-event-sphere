import { useState, useEffect } from "react";
import toast from "react-hot-toast";
import {
  FiDownload,
  FiFileText,
  FiUsers,
  FiCalendar,
  FiCheckSquare,
  FiAward,
  FiCheckCircle,
  FiSliders,
  FiEye,
  FiShield,
  FiStar,
  FiUploadCloud,
} from "react-icons/fi";
import { motion } from "framer-motion";
import PageTransition from "../../components/common/PageTransition.jsx";
import ReportConfigModal from "../../components/reports/ReportConfigModal.jsx";
import EventReportModal from "../../components/events/EventReportModal.jsx";
import {
  adminService,
  certificateService,
  eventService,
  facultyApprovalService,
  feedbackService,
  registrationService,
  resultService,
  volunteerApprovalService,
} from "../../api/services.js";
import { formatDate } from "../../utils/format.js";
import { generateCustomReportPDF } from "../../utils/pdfReportGenerator.js";
import { useRealtime } from "../../context/RealtimeContext.jsx";

export default function AdminReports() {
  const { addListener } = useRealtime();
  const [downloading, setDownloading] = useState({});
  const [activeConfigReport, setActiveConfigReport] = useState(null);
  const [eventsList, setEventsList] = useState([]);
  const [selectedEventId, setSelectedEventId] = useState("");
  const [eventModalOpen, setEventModalOpen] = useState(false);

  const selectedEventReport = eventsList.find((item) => String(item.id) === String(selectedEventId)) || null;

  const fetchAllEventsList = async () => {
    const first = await eventService.list({ page: 1, page_size: 100 });
    const items = [...(first?.data?.items || [])];
    const total = first?.data?.total || items.length;
    const totalPages = Math.ceil(total / 100);
    if (totalPages > 1) {
      const rest = await Promise.all(
        Array.from({ length: totalPages - 1 }, (_, i) =>
          eventService.list({ page: i + 2, page_size: 100 }).then(({ data }) => data?.items || []).catch(() => [])
        )
      );
      rest.forEach((arr) => items.push(...arr));
    }
    return items;
  };

  // Load events for event selector and keep refreshed in real time
  useEffect(() => {
    const loadEvents = () => {
      fetchAllEventsList()
        .then((items) => setEventsList(items))
        .catch((err) => console.log("Failed to load events for reports filter:", err));
    };
    loadEvents();
    const remove = addListener((msg) => {
      if (
        msg.type === "EVENT_CREATED" ||
        msg.type === "EVENT_UPDATED" ||
        msg.type === "EVENT_DELETED" ||
        msg.type === "REGISTRATION_CREATED" ||
        msg.type === "FEEDBACK_UPDATED" ||
        msg.type === "RESULT_UPDATED" ||
        msg.type === "CERTIFICATE_UPDATED"
      ) {
        loadEvents();
      }
    });
    return () => remove();
  }, [addListener]);

  // -------------------------------------------------------------
  // REPORT 1: FACULTY DIRECTORY
  // -------------------------------------------------------------
  const facultyColumns = [
    { key: "id", label: "Faculty ID" },
    { key: "name", label: "Full Name" },
    { key: "email", label: "Email Address" },
    { key: "phone", label: "Phone" },
    { key: "department", label: "Department" },
    { key: "active_tasks", label: "Active Tasks" },
    { key: "completed_tasks", label: "Completed Tasks" },
    { key: "events_count", label: "Events Organized" },
    { key: "joined_date", label: "Joined Date" },
  ];

  const fetchFacultyReportData = async (config) => {
    const { data } = await adminService.facultyList();
    let faculty = data || [];

    // Date filtering if configured
    if (config.startDate) {
      faculty = faculty.filter((f) => new Date(f.created_at) >= new Date(config.startDate));
    }
    if (config.endDate) {
      faculty = faculty.filter((f) => new Date(f.created_at) <= new Date(config.endDate + "T23:59:59"));
    }

    // Sorting
    faculty.sort((a, b) => {
      let valA = a[config.sortBy] || a.name || "";
      let valB = b[config.sortBy] || b.name || "";
      if (typeof valA === "string") valA = valA.toLowerCase();
      if (typeof valB === "string") valB = valB.toLowerCase();
      return config.sortOrder === "desc"
        ? valA < valB ? 1 : -1
        : valA > valB ? 1 : -1;
    });

    const activeColDefs = facultyColumns.filter((c) => config.selectedColumns.includes(c.key));
    const headers = activeColDefs.map((c) => c.label);

    const rows = faculty.map((f) => {
      const rowMap = {
        id: f.registration_number || `FAC-${f.id}`,
        name: f.name,
        email: f.email,
        phone: f.phone || "N/A",
        department: f.department || "General",
        active_tasks: f.active_tasks_count || 0,
        completed_tasks: f.completed_tasks_count || 0,
        events_count: f.events_organized_count || 0,
        joined_date: formatDate(f.created_at),
      };
      return activeColDefs.map((c) => rowMap[c.key]);
    });

    const totalActiveTasks = faculty.reduce((acc, f) => acc + (f.active_tasks_count || 0), 0);
    const totalEvents = faculty.reduce((acc, f) => acc + (f.events_organized_count || 0), 0);

    return {
      headers,
      rows,
      summaryCards: [
        { label: "Total Faculty", value: faculty.length, color: [79, 70, 229] },
        { label: "Active Duties", value: totalActiveTasks, color: [245, 158, 11] },
        { label: "Events Organized", value: totalEvents, color: [16, 185, 129] },
      ],
      metadata: [
        { label: "Department Filter", value: "All Departments" },
        { label: "Active Roster", value: `${faculty.length} Members` },
      ],
    };
  };

  // -------------------------------------------------------------
  // REPORT 2: FACULTY ASSIGNMENTS
  // -------------------------------------------------------------
  const assignmentColumns = [
    { key: "id", label: "Task ID" },
    { key: "title", label: "Task Title" },
    { key: "faculty_name", label: "Assigned Faculty" },
    { key: "department", label: "Department" },
    { key: "priority", label: "Priority" },
    { key: "status", label: "Status" },
    { key: "deadline", label: "Deadline" },
    { key: "event_title", label: "Associated Event" },
    { key: "created_at", label: "Created Date" },
  ];

  const assignmentStatuses = [
    { value: "pending", label: "Pending" },
    { value: "in_progress", label: "In Progress" },
    { value: "completed", label: "Completed" },
  ];

  const fetchAssignmentsReportData = async (config) => {
    const { data } = await adminService.assignments();
    let tasks = data || [];

    // Filter status
    if (config.statusFilter && config.statusFilter !== "all") {
      tasks = tasks.filter((t) => (t.status || "").toLowerCase() === config.statusFilter.toLowerCase());
    }

    // Filter event
    if (config.selectedEventId && config.selectedEventId !== "all") {
      tasks = tasks.filter((t) => String(t.event_id) === String(config.selectedEventId));
    }

    // Date range
    if (config.startDate) {
      tasks = tasks.filter((t) => new Date(t.created_at) >= new Date(config.startDate));
    }
    if (config.endDate) {
      tasks = tasks.filter((t) => new Date(t.created_at) <= new Date(config.endDate + "T23:59:59"));
    }

    const activeColDefs = assignmentColumns.filter((c) => config.selectedColumns.includes(c.key));
    const headers = activeColDefs.map((c) => c.label);

    const rows = tasks.map((t) => {
      const rowMap = {
        id: `TASK-${t.id}`,
        title: t.title,
        faculty_name: t.faculty_name || "Faculty",
        department: t.faculty_department || "General",
        priority: t.priority?.toUpperCase() || "MEDIUM",
        status: t.status?.toUpperCase() || "PENDING",
        deadline: t.deadline || "None",
        event_title: t.event_title || "N/A",
        created_at: formatDate(t.created_at),
      };
      return activeColDefs.map((c) => rowMap[c.key]);
    });

    const completedCount = tasks.filter((t) => (t.status || "").toLowerCase() === "completed").length;
    const pendingCount = tasks.length - completedCount;

    return {
      headers,
      rows,
      summaryCards: [
        { label: "Total Tasks", value: tasks.length, color: [79, 70, 229] },
        { label: "Completed", value: completedCount, color: [16, 185, 129] },
        { label: "Pending", value: pendingCount, color: [245, 158, 11] },
      ],
      metadata: [
        { label: "Status Filter", value: config.statusFilter.toUpperCase() },
        { label: "Target Records", value: `${tasks.length} Duties` },
      ],
    };
  };

  // -------------------------------------------------------------
  // REPORT 3: MASTER EVENTS CATALOG
  // -------------------------------------------------------------
  const eventColumns = [
    { key: "id", label: "Event ID" },
    { key: "title", label: "Event Title" },
    { key: "category", label: "Category" },
    { key: "organizer", label: "Organizer" },
    { key: "event_date", label: "Date & Time" },
    { key: "venue", label: "Venue" },
    { key: "total_seats", label: "Capacity" },
    { key: "available_seats", label: "Available Seats" },
    { key: "fill_rate", label: "Fill Rate" },
  ];

  const fetchEventsReportData = async (config) => {
    let events = await fetchAllEventsList();

    // Filter event
    if (config.selectedEventId && config.selectedEventId !== "all") {
      events = events.filter((e) => String(e.id) === String(config.selectedEventId));
    }

    // Date range
    if (config.startDate) {
      events = events.filter((e) => new Date(e.event_date) >= new Date(config.startDate));
    }
    if (config.endDate) {
      events = events.filter((e) => new Date(e.event_date) <= new Date(config.endDate));
    }

    const activeColDefs = eventColumns.filter((c) => config.selectedColumns.includes(c.key));
    const headers = activeColDefs.map((c) => c.label);

    const rows = events.map((e) => {
      const booked = Math.max(0, (e.total_seats || 0) - (e.available_seats || 0));
      const fillPct = e.total_seats > 0 ? Math.round((booked / e.total_seats) * 100) : 0;
      const rowMap = {
        id: `EVT-${e.id}`,
        title: e.title,
        category: e.category || "General",
        organizer: e.organizer_name || "Faculty Coordinator",
        event_date: `${e.event_date} ${e.event_time ? `(${e.event_time})` : ""}`,
        venue: e.venue || "Campus Venue",
        total_seats: e.total_seats || 0,
        available_seats: e.available_seats || 0,
        fill_rate: `${fillPct}% (${booked} Booked)`,
      };
      return activeColDefs.map((c) => rowMap[c.key]);
    });

    const totalCap = events.reduce((acc, e) => acc + (e.total_seats || 0), 0);
    const totalAvail = events.reduce((acc, e) => acc + (e.available_seats || 0), 0);

    return {
      headers,
      rows,
      summaryCards: [
        { label: "Total Events", value: events.length, color: [79, 70, 229] },
        { label: "Campus Capacity", value: totalCap, color: [14, 165, 233] },
        { label: "Total Booked", value: totalCap - totalAvail, color: [16, 185, 129] },
      ],
      metadata: [
        { label: "Scope", value: "Campus Event Portfolio" },
        { label: "Event Count", value: `${events.length} Events` },
      ],
    };
  };

  // -------------------------------------------------------------
  // REPORT 4: ALL REGISTRATIONS MASTER REPORT
  // -------------------------------------------------------------
  const registrationColumns = [
    { key: "student_name", label: "Student Name" },
    { key: "reg_no", label: "Registration No" },
    { key: "email", label: "Email" },
    { key: "department", label: "Department" },
    { key: "event_title", label: "Event Title" },
    { key: "ticket_code", label: "Ticket Code" },
    { key: "status", label: "Status" },
    { key: "attendance", label: "Attendance" },
    { key: "registered_at", label: "Registration Date" },
  ];

  const registrationStatuses = [
    { value: "approved", label: "Approved" },
    { value: "pending", label: "Pending" },
    { value: "attended", label: "Attended / Present" },
    { value: "rejected", label: "Rejected" },
  ];

  const fetchRegistrationsReportData = async (config) => {
    let events = eventsList.length ? eventsList : await fetchAllEventsList();

    if (config.selectedEventId && config.selectedEventId !== "all") {
      events = events.filter((e) => String(e.id) === String(config.selectedEventId));
    }

    const regResponses = await Promise.all(
      events.map((ev) =>
        registrationService
          .forEvent(ev.id)
          .then(({ data: regs }) => (regs || []).map((r) => ({ ...r, eventTitle: ev.title, eventCategory: ev.category })))
          .catch(() => [])
      )
    );
    let allRegs = regResponses.flat();

    // Status filter
    if (config.statusFilter && config.statusFilter !== "all") {
      if (config.statusFilter === "attended") {
        allRegs = allRegs.filter((r) => r.status === "attended" || Boolean(r.checked_in_at));
      } else {
        allRegs = allRegs.filter((r) => (r.status || "").toLowerCase() === config.statusFilter.toLowerCase());
      }
    }

    // Date range
    if (config.startDate) {
      allRegs = allRegs.filter((r) => new Date(r.registered_at) >= new Date(config.startDate));
    }
    if (config.endDate) {
      allRegs = allRegs.filter((r) => new Date(r.registered_at) <= new Date(config.endDate + "T23:59:59"));
    }

    const activeColDefs = registrationColumns.filter((c) => config.selectedColumns.includes(c.key));
    const headers = activeColDefs.map((c) => c.label);

    const rows = allRegs.map((r) => {
      const isAttended = r.status === "attended" || r.status === "completed" || Boolean(r.checked_in_at);
      const rowMap = {
        student_name: r.student?.name || `Student #${r.student_id}`,
        reg_no: r.student?.registration_number || "N/A",
        email: r.student?.email || "N/A",
        department: r.student?.department || "N/A",
        event_title: r.eventTitle || "Campus Event",
        ticket_code: r.ticket_code || "N/A",
        status: (r.status || "approved").toUpperCase(),
        attendance: isAttended ? "PRESENT" : "PENDING",
        registered_at: formatDate(r.registered_at),
      };
      return activeColDefs.map((c) => rowMap[c.key]);
    });

    const attendedCount = allRegs.filter((r) => r.status === "attended" || Boolean(r.checked_in_at)).length;

    return {
      headers,
      rows,
      summaryCards: [
        { label: "Total Registrations", value: allRegs.length, color: [79, 70, 229] },
        { label: "Confirmed Present", value: attendedCount, color: [16, 185, 129] },
        { label: "Pending Attendance", value: Math.max(0, allRegs.length - attendedCount), color: [245, 158, 11] },
      ],
      metadata: [
        { label: "Target Scope", value: config.selectedEventId === "all" ? "All Events" : "Filtered Event" },
        { label: "Records", value: `${allRegs.length} Registrations` },
      ],
    };
  };

  // -------------------------------------------------------------
  // REPORT 5: ALL ATTENDANCE LOGS REPORT
  // -------------------------------------------------------------
  const attendanceColumns = [
    { key: "student_name", label: "Student Name" },
    { key: "reg_no", label: "Registration No" },
    { key: "department", label: "Department" },
    { key: "event_title", label: "Event Title" },
    { key: "ticket_code", label: "Ticket Code" },
    { key: "checked_in_at", label: "Check-in Timestamp" },
    { key: "verified_by", label: "Verified By" },
    { key: "status", label: "Attendance Status" },
  ];

  const fetchAttendanceReportData = async (config) => {
    let events = eventsList.length ? eventsList : await fetchAllEventsList();

    if (config.selectedEventId && config.selectedEventId !== "all") {
      events = events.filter((e) => String(e.id) === String(config.selectedEventId));
    }

    const attResponses = await Promise.all(
      events.map((ev) =>
        registrationService
          .forEvent(ev.id)
          .then(({ data: regs }) =>
            (regs || [])
              .filter((r) => r.status === "attended" || r.status === "completed" || Boolean(r.checked_in_at))
              .map((r) => ({ ...r, eventTitle: ev.title }))
          )
          .catch(() => [])
      )
    );
    let allAttended = attResponses.flat();

    // Date range
    if (config.startDate) {
      allAttended = allAttended.filter(
        (r) => r.checked_in_at && new Date(r.checked_in_at) >= new Date(config.startDate)
      );
    }
    if (config.endDate) {
      allAttended = allAttended.filter(
        (r) => r.checked_in_at && new Date(r.checked_in_at) <= new Date(config.endDate + "T23:59:59")
      );
    }

    const activeColDefs = attendanceColumns.filter((c) => config.selectedColumns.includes(c.key));
    const headers = activeColDefs.map((c) => c.label);

    const rows = allAttended.map((r) => {
      const rowMap = {
        student_name: r.student?.name || `Student #${r.student_id}`,
        reg_no: r.student?.registration_number || "N/A",
        department: r.student?.department || "General",
        event_title: r.eventTitle || "Campus Event",
        ticket_code: r.ticket_code || "N/A",
        checked_in_at: r.checked_in_at ? formatDate(r.checked_in_at) : "Confirmed",
        verified_by: r.checked_in_by || "Volunteer Desk",
        status: "PRESENT",
      };
      return activeColDefs.map((c) => rowMap[c.key]);
    });

    return {
      headers,
      rows,
      summaryCards: [
        { label: "Verified Attendees", value: allAttended.length, color: [16, 185, 129] },
        { label: "Attendance Status", value: "Confirmed Present", color: [79, 70, 229] },
      ],
      metadata: [
        { label: "Verification Source", value: "QR Check-in & Volunteer Desk" },
        { label: "Total Checked In", value: `${allAttended.length} Students` },
      ],
    };
  };

  // -------------------------------------------------------------
  // REPORT 6: ALL EVENT RESULTS & WINNERS
  // -------------------------------------------------------------
  const resultsColumns = [
    { key: "event_title", label: "Event Title" },
    { key: "position", label: "Award Position" },
    { key: "student_name", label: "Student Name" },
    { key: "reg_no", label: "Registration No" },
    { key: "department", label: "Department" },
    { key: "score", label: "Remarks / Score" },
    { key: "certificate", label: "Certificate Issued" },
    { key: "declared_by", label: "Declared By" },
    { key: "declared_at", label: "Declared Date" },
  ];

  const fetchResultsReportData = async (config) => {
    let events = eventsList.length ? eventsList : await fetchAllEventsList();

    if (config.selectedEventId && config.selectedEventId !== "all") {
      events = events.filter((e) => String(e.id) === String(config.selectedEventId));
    }

    const resultResponses = await Promise.all(
      events.map((ev) =>
        resultService
          .forEvent(ev.id)
          .then(({ data: resList }) => (resList || []).map((res) => ({ ...res, eventTitle: ev.title })))
          .catch(() => [])
      )
    );
    const allResults = resultResponses.flat();

    const activeColDefs = resultsColumns.filter((c) => config.selectedColumns.includes(c.key));
    const headers = activeColDefs.map((c) => c.label);

    const rows = allResults.map((res) => {
      const rowMap = {
        event_title: res.eventTitle || "Campus Event",
        position: res.position || "Winner",
        student_name: res.student_name || "Student",
        reg_no: res.registration_number || "N/A",
        department: res.student_department || "General",
        score: res.score_or_remarks || "—",
        certificate: res.certificate_id ? `Issued (ESP-${res.certificate_id})` : "Pending",
        declared_by: res.declared_by_name || "Faculty Coordinator",
        declared_at: formatDate(res.created_at),
      };
      return activeColDefs.map((c) => rowMap[c.key]);
    });

    const certIssuedCount = allResults.filter((r) => Boolean(r.certificate_id)).length;

    return {
      headers,
      rows,
      summaryCards: [
        { label: "Declared Winners", value: allResults.length, color: [245, 158, 11] },
        { label: "Certificates Generated", value: certIssuedCount, color: [16, 185, 129] },
      ],
      metadata: [
        { label: "Standings Roster", value: "Official Results Ledger" },
        { label: "Total Awardees", value: `${allResults.length} Positions` },
      ],
    };
  };

  // -------------------------------------------------------------
  // REPORT 7: FACULTY APPROVALS ROSTER
  // -------------------------------------------------------------
  const approvalRosterColumns = [
    { key: "reg_no", label: "ID / Register No" },
    { key: "name", label: "Full Name" },
    { key: "email", label: "Email" },
    { key: "department", label: "Department" },
    { key: "approval_status", label: "Approval Status" },
    { key: "created_at", label: "Registered On" },
  ];

  const approvalStatuses = [
    { value: "APPROVED", label: "Approved" },
    { value: "PENDING", label: "Pending" },
    { value: "REJECTED", label: "Rejected" },
  ];

  const buildRosterReport = async (list, roleLabel, config, statsObj) => {
    let users = [...(list || [])];
    if (config.statusFilter && config.statusFilter !== "all") {
      users = users.filter((u) => (u.approval_status || "PENDING").toUpperCase() === config.statusFilter.toUpperCase());
    }
    if (config.startDate) {
      users = users.filter((u) => u.created_at && new Date(u.created_at) >= new Date(config.startDate));
    }
    if (config.endDate) {
      users = users.filter((u) => u.created_at && new Date(u.created_at) <= new Date(config.endDate + "T23:59:59"));
    }
    const activeCols = approvalRosterColumns.filter((c) => config.selectedColumns.includes(c.key));
    const headers = activeCols.map((c) => c.label);
    const rows = users.map((u) => {
      const map = {
        reg_no: u.registration_number || `${roleLabel.slice(0, 3).toUpperCase()}-${u.id}`,
        name: u.name || roleLabel,
        email: u.email || "N/A",
        department: u.department || "General",
        approval_status: (u.approval_status || "PENDING").toUpperCase(),
        created_at: u.created_at ? formatDate(u.created_at) : "—",
      };
      return activeCols.map((c) => map[c.key]);
    });
    return {
      headers,
      rows,
      summaryCards: [
        { label: `Total ${roleLabel}s`, value: statsObj?.total_count ?? users.length, color: [79, 70, 229] },
        { label: "Approved", value: statsObj?.approved_count ?? users.filter((u) => u.approval_status === "APPROVED").length, color: [16, 185, 129] },
        { label: "Pending", value: statsObj?.pending_count ?? users.filter((u) => (u.approval_status || "PENDING") === "PENDING").length, color: [245, 158, 11] },
        { label: "Rejected", value: statsObj?.rejected_count ?? users.filter((u) => u.approval_status === "REJECTED").length, color: [239, 68, 68] },
      ],
      metadata: [
        { label: "Approval Filter", value: (config.statusFilter || "all").toUpperCase() },
        { label: "Records Exported", value: `${users.length} ${roleLabel}s` },
      ],
    };
  };

  const fetchFacultyApprovalsReportData = async (config) => {
    const { data } = await adminService.facultyApprovals();
    return buildRosterReport(data?.faculty || [], "Faculty", config, data);
  };

  const fetchStudentApprovalsReportData = async (config) => {
    const { data } = await facultyApprovalService.studentApprovals();
    return buildRosterReport(data?.students || [], "Student", config, data);
  };

  const fetchVolunteerApprovalsReportData = async (config) => {
    const { data } = await volunteerApprovalService.volunteerApprovals();
    return buildRosterReport(data?.volunteers || [], "Volunteer", config, data);
  };

  // -------------------------------------------------------------
  // REPORT 10: ISSUED CERTIFICATES LEDGER
  // -------------------------------------------------------------
  const certificateColumns = [
    { key: "id", label: "Cert ID" },
    { key: "student_name", label: "Recipient" },
    { key: "reg_no", label: "Register No" },
    { key: "event_title", label: "Event" },
    { key: "title", label: "Certificate Title" },
    { key: "award_standing", label: "Standing" },
    { key: "mode", label: "Issuance Mode" },
    { key: "uploaded_at", label: "Issued Date" },
  ];

  const fetchCertificatesReportData = async (config) => {
    const { data } = await certificateService.facultyUploaded();
    let certs = data || [];
    if (config.selectedEventId && config.selectedEventId !== "all") {
      certs = certs.filter((c) => String(c.event_id) === String(config.selectedEventId));
    }
    if (config.startDate) {
      certs = certs.filter((c) => c.uploaded_at && new Date(c.uploaded_at) >= new Date(config.startDate));
    }
    if (config.endDate) {
      certs = certs.filter((c) => c.uploaded_at && new Date(c.uploaded_at) <= new Date(config.endDate + "T23:59:59"));
    }
    const activeCols = certificateColumns.filter((c) => config.selectedColumns.includes(c.key));
    const headers = activeCols.map((c) => c.label);
    const rows = certs.map((c) => {
      const map = {
        id: `ESP-${String(c.id).padStart(4, "0")}`,
        student_name: c.student_name || "Student",
        reg_no: c.registration_number || "N/A",
        event_title: c.event_title || "Campus Event",
        title: c.title || "Certificate",
        award_standing: c.award_standing || "Participation",
        mode: (c.certificate_issuance_mode || "auto").toUpperCase(),
        uploaded_at: c.uploaded_at ? formatDate(c.uploaded_at) : "—",
      };
      return activeCols.map((col) => map[col.key]);
    });
    return {
      headers,
      rows,
      summaryCards: [
        { label: "Total Certificates", value: certs.length, color: [79, 70, 229] },
        { label: "Auto-Generated", value: certs.filter((c) => c.certificate_issuance_mode !== "upload").length, color: [16, 185, 129] },
      ],
      metadata: [
        { label: "Scope", value: "All Issued Certificates" },
        { label: "Records", value: `${certs.length} Certificates` },
      ],
    };
  };

  // -------------------------------------------------------------
  // REPORT 11: EVENT REVIEWS & PARTICIPANT FEEDBACK
  // -------------------------------------------------------------
  const reviewsColumns = [
    { key: "event_title", label: "Event Title" },
    { key: "student_name", label: "Student Name" },
    { key: "reg_no", label: "Register No" },
    { key: "rating", label: "Rating" },
    { key: "comment", label: "Participant Comment" },
    { key: "created_at", label: "Submitted At" },
  ];

  const reviewRatingStatuses = [
    { value: "5", label: "5 Stars" },
    { value: "4", label: "4 Stars" },
    { value: "3", label: "3 Stars" },
    { value: "2", label: "2 Stars" },
    { value: "1", label: "1 Star" },
  ];

  const fetchReviewsReportData = async (config) => {
    const { data } = await feedbackService.getFacultyFeedbacks();
    let reviews = data?.recent_feedback || [];
    if (config.selectedEventId && config.selectedEventId !== "all") {
      reviews = reviews.filter((r) => String(r.event_id) === String(config.selectedEventId));
    }
    if (config.statusFilter && config.statusFilter !== "all") {
      reviews = reviews.filter((r) => String(r.rating) === String(config.statusFilter));
    }
    if (config.startDate) {
      reviews = reviews.filter((r) => r.created_at && new Date(r.created_at) >= new Date(config.startDate));
    }
    if (config.endDate) {
      reviews = reviews.filter((r) => r.created_at && new Date(r.created_at) <= new Date(config.endDate + "T23:59:59"));
    }
    const activeCols = reviewsColumns.filter((c) => config.selectedColumns.includes(c.key));
    const headers = activeCols.map((c) => c.label);
    const rows = reviews.map((r) => {
      const map = {
        event_title: r.event_title || `Event #${r.event_id}`,
        student_name: r.student_name || "Verified Student",
        reg_no: r.student_reg_no || "N/A",
        rating: `${r.rating}/5 ★`,
        comment: r.comment || r.comments || "No written comment provided.",
        created_at: r.created_at ? formatDate(r.created_at) : "—",
      };
      return activeCols.map((c) => map[c.key]);
    });
    const avg = reviews.length > 0 ? (reviews.reduce((a, r) => a + (Number(r.rating) || 0), 0) / reviews.length).toFixed(2) : "0.00";
    return {
      headers,
      rows,
      summaryCards: [
        { label: "Total Reviews", value: reviews.length, color: [79, 70, 229] },
        { label: "Average Rating", value: `${avg} / 5.0`, color: [245, 158, 11] },
      ],
      metadata: [
        { label: "Event Filter", value: config.selectedEventId === "all" ? "All Events" : `Event #${config.selectedEventId}` },
        { label: "Total Feedbacks", value: `${reviews.length} Reviews` },
      ],
    };
  };

  // Official Backend ReportLab Roster PDF Shortcut Handler
  const handleRosterPdf = async (domain, statusType) => {
    const key = `${domain}_${statusType}`;
    setDownloading((prev) => ({ ...prev, [key]: true }));
    try {
      if (domain === "faculty") await adminService.downloadFacultyPdf(statusType);
      else if (domain === "students") await facultyApprovalService.downloadStudentPdf(statusType);
      else if (domain === "volunteers") await volunteerApprovalService.downloadVolunteerPdf(statusType);
      toast.success(`Official ${statusType.toUpperCase()} ${domain} PDF downloaded!`);
    } catch (err) {
      toast.error(err?.response?.data?.detail || `Failed to download ${domain} PDF.`);
    } finally {
      setDownloading((prev) => ({ ...prev, [key]: false }));
    }
  };

  // Quick Direct PDF Download Helper
  const handleQuickDownload = async (reportKey, fetchFn, defaultTitle, defaultSubtitle) => {
    setDownloading((prev) => ({ ...prev, [reportKey]: true }));
    try {
      const data = await fetchFn({
        selectedColumns: (reportCards.find((r) => r.key === reportKey)?.availableColumns || []).map((c) => c.key),
        selectedEventId: "all",
        statusFilter: "all",
        sortBy: "",
        sortOrder: "asc",
        includeSummary: true,
        orientation: "landscape",
      });

      await generateCustomReportPDF({
        title: defaultTitle,
        subtitle: defaultSubtitle,
        headers: data.headers || [],
        rows: data.rows || [],
        orientation: "landscape",
        includeSummary: true,
        summaryCards: data.summaryCards || [],
        metadata: data.metadata || [],
      });

      toast.success(`${defaultTitle} downloaded as PDF!`);
    } catch (err) {
      console.error("Quick export error:", err);
      toast.error("Failed to generate report PDF.");
    } finally {
      setDownloading((prev) => ({ ...prev, [reportKey]: false }));
    }
  };


  const reportCards = [
    {
      key: "faculty",
      title: "Faculty Directory & Allocation Report",
      desc: "Complete faculty roster, departments, assigned administrative duties, and contact directory.",
      icon: FiUsers,
      color: "#8b5cf6",
      defaultTitle: "EventSphere Faculty Directory Report",
      defaultSubtitle: "Official Faculty Duties & Roster Ledger",
      availableColumns: facultyColumns,
      fetchDataFn: fetchFacultyReportData,
    },
    {
      key: "assignments",
      title: "Faculty Work Assignments Report",
      desc: "All administrative task allocations, priority ratings, status updates, and deadline milestones.",
      icon: FiCheckSquare,
      color: "#f59e0b",
      defaultTitle: "EventSphere Faculty Work Assignments Report",
      defaultSubtitle: "Administrative Duty Allocations & Milestones",
      availableColumns: assignmentColumns,
      availableStatuses: assignmentStatuses,
      fetchDataFn: fetchAssignmentsReportData,
    },
    {
      key: "events",
      title: "Master Events Catalog",
      desc: "All events, capacities, date & venues, organizers, and registration fill rates.",
      icon: FiCalendar,
      color: "#0ea5e9",
      defaultTitle: "EventSphere Master Events Catalog",
      defaultSubtitle: "Campus Events Schedule, Venues & Capacities",
      availableColumns: eventColumns,
      fetchDataFn: fetchEventsReportData,
    },
    {
      key: "registrations",
      title: "Student Registrations Master Report",
      desc: "Comprehensive database of student event registrations, team formations, and ticket codes.",
      icon: FiFileText,
      color: "#d946ef",
      defaultTitle: "EventSphere Student Registrations Report",
      defaultSubtitle: "Complete Student Registrations & Ticket Codes",
      availableColumns: registrationColumns,
      availableStatuses: registrationStatuses,
      fetchDataFn: fetchRegistrationsReportData,
    },
    {
      key: "attendance",
      title: "Campus Attendance Logs Report",
      desc: "Verified attendee check-in logs, check-in timestamps, and volunteer verifier records.",
      icon: FiCheckCircle,
      color: "#22c55e",
      defaultTitle: "EventSphere Verified Attendance Report",
      defaultSubtitle: "Official Attendee Check-In Log & Timestamps",
      availableColumns: attendanceColumns,
      fetchDataFn: fetchAttendanceReportData,
    },
    {
      key: "results",
      title: "Event Results & Winners Summary",
      desc: "Institutional standings, awarded winner positions, certificate links, and faculty remarks.",
      icon: FiAward,
      color: "#ec4899",
      defaultTitle: "EventSphere Event Standings & Winners Report",
      defaultSubtitle: "Official Campus Award Standings & Certificates",
      availableColumns: resultsColumns,
      fetchDataFn: fetchResultsReportData,
    },
    {
      key: "reviews",
      title: "Event Reviews & Participant Feedback Report",
      desc: "Verified participant star ratings, feedback comments, sentiment scores, and event-wise review summaries.",
      icon: FiStar,
      color: "#eab308",
      defaultTitle: "EventSphere Event Reviews & Feedback Report",
      defaultSubtitle: "Verified Student Ratings & Feedback Ledger",
      availableColumns: reviewsColumns,
      availableStatuses: reviewRatingStatuses,
      fetchDataFn: fetchReviewsReportData,
    },
    {
      key: "students_roster",
      title: "Student Approvals & Directory Report",
      desc: "Full student directory with approval status (Pending, Approved, Rejected), department, and register numbers.",
      icon: FiUsers,
      color: "#3b82f6",
      defaultTitle: "EventSphere Student Directory & Approvals Report",
      defaultSubtitle: "Institutional Student Verification Ledger",
      availableColumns: approvalRosterColumns,
      availableStatuses: approvalStatuses,
      fetchDataFn: fetchStudentApprovalsReportData,
    },
    {
      key: "faculty_approvals",
      title: "Faculty Approvals & Verification Report",
      desc: "Faculty onboarding statuses across Pending, Approved, and Rejected coordinators with departments.",
      icon: FiShield,
      color: "#6366f1",
      defaultTitle: "EventSphere Faculty Approvals Report",
      defaultSubtitle: "Faculty Onboarding & Account Status Ledger",
      availableColumns: approvalRosterColumns,
      availableStatuses: approvalStatuses,
      fetchDataFn: fetchFacultyApprovalsReportData,
    },
    {
      key: "volunteers_roster",
      title: "Volunteer Approvals & Directory Report",
      desc: "Campus volunteer roster with approval status, department, and verification metadata.",
      icon: FiCheckCircle,
      color: "#14b8a6",
      defaultTitle: "EventSphere Volunteer Directory & Approvals Report",
      defaultSubtitle: "Volunteer Gate Coordination Ledger",
      availableColumns: approvalRosterColumns,
      availableStatuses: approvalStatuses,
      fetchDataFn: fetchVolunteerApprovalsReportData,
    },
    {
      key: "certificates",
      title: "Issued Certificates Ledger Report",
      desc: "Complete institutional ledger of auto-generated and uploaded certificates across all events and students.",
      icon: FiUploadCloud,
      color: "#a855f7",
      defaultTitle: "EventSphere Issued Certificates Report",
      defaultSubtitle: "Official Digital Credential Issuance Ledger",
      availableColumns: certificateColumns,
      fetchDataFn: fetchCertificatesReportData,
    },
  ];

  return (
    <PageTransition>
      <div className="section-head" style={{ marginBottom: 24 }}>
        <div>
          <h1 className="page-title">Institutional Reports & PDF Center</h1>
          <p className="page-subtitle" style={{ marginBottom: 0 }}>
            Generate, customize, and download official PDF reports with selectable text for accreditation and audit trails.
          </p>
        </div>
      </div>

      {/* EVENT-SPECIFIC EXECUTIVE REPORT SELECTOR (REQUIREMENT 4) */}
      <div
        className="glass-card"
        style={{
          padding: "20px 24px",
          marginBottom: 28,
          background: "linear-gradient(135deg, rgba(99, 102, 241, 0.12) 0%, rgba(168, 85, 247, 0.08) 100%)",
          border: "1px solid rgba(139, 92, 246, 0.3)",
          boxShadow: "0 10px 30px rgba(139, 92, 246, 0.1)",
        }}
      >
        <div style={{ display: "flex", flexWrap: "wrap", alignItems: "center", justifyContent: "space-between", gap: 16 }}>
          <div style={{ display: "flex", alignItems: "center", gap: 14 }}>
            <div
              style={{
                width: 44,
                height: 44,
                borderRadius: 12,
                background: "linear-gradient(135deg, #6366f1, #a855f7)",
                display: "flex",
                alignItems: "center",
                justifyContent: "center",
                color: "#ffffff",
                boxShadow: "0 6px 16px rgba(99, 102, 241, 0.3)",
              }}
            >
              <FiFileText size={22} />
            </div>
            <div>
              <h3 style={{ fontSize: 16, fontWeight: 700, color: "#ffffff", margin: 0 }}>
                Individual Event Executive Report & PDF
              </h3>
              <p style={{ fontSize: 13, color: "var(--text-muted)", margin: "4px 0 0" }}>
                Generate official ReportLab PDF reports containing event summaries, KPI analytics, and complete attendee rosters.
              </p>
            </div>
          </div>

          <div style={{ display: "flex", alignItems: "center", gap: 10, flexWrap: "wrap", width: "100%", maxWidth: 620 }}>
            <select
              className="form-input"
              style={{ flex: 1, minWidth: 240, borderRadius: 10, padding: "9px 14px", background: "rgba(15, 23, 42, 0.8)" }}
              value={selectedEventId}
              onChange={(e) => {
                setSelectedEventId(e.target.value);
              }}
            >
              <option value="">-- Select an Event to Inspect or Download PDF --</option>
              {eventsList.map((ev) => (
                <option key={ev.id} value={ev.id}>
                  {ev.title} ({ev.category} · {formatDate(ev.event_date)})
                </option>
              ))}
            </select>

            <button
              type="button"
              className="btn btn-primary btn-sm"
              disabled={!selectedEventReport}
              onClick={() => setEventModalOpen(true)}
              style={{ padding: "9px 18px", borderRadius: 10, display: "flex", alignItems: "center", gap: 6 }}
            >
              <FiEye size={15} /> Preview & View
            </button>

            <button
              type="button"
              className="btn btn-outline btn-sm"
              disabled={!selectedEventReport || downloading.exec_pdf}
              onClick={async () => {
                if (!selectedEventReport) return;
                setDownloading((p) => ({ ...p, exec_pdf: true }));
                try {
                  await eventService.downloadReportPdf(selectedEventReport.id, selectedEventReport.title);
                  toast.success("Official Event PDF downloaded!");
                } catch (err) {
                  toast.error("Failed to download event PDF.");
                } finally {
                  setDownloading((p) => ({ ...p, exec_pdf: false }));
                }
              }}
              style={{ padding: "9px 16px", borderRadius: 10, display: "flex", alignItems: "center", gap: 6 }}
            >
              <FiDownload size={15} /> {downloading.exec_pdf ? "Downloading..." : "Download PDF"}
            </button>
          </div>
        </div>
      </div>

      {/* OFFICIAL ROSTER QUICK PDF DOWNLOADS (STUDENTS / FACULTY / VOLUNTEERS) */}
      <div
        className="glass-card"
        style={{
          padding: "18px 22px",
          marginBottom: 26,
          display: "grid",
          gridTemplateColumns: "repeat(auto-fit, minmax(260px, 1fr))",
          gap: 14,
        }}
      >
        {[
          { domain: "students", label: "Student Roster PDFs" },
          { domain: "faculty", label: "Faculty Roster PDFs" },
          { domain: "volunteers", label: "Volunteer Roster PDFs" },
        ].map((grp) => (
          <div
            key={grp.domain}
            style={{
              padding: "12px 14px",
              borderRadius: 14,
              background: "var(--bg-base)",
              border: "1px solid var(--border-color)",
            }}
          >
            <div style={{ fontSize: 13.5, fontWeight: 700, marginBottom: 8 }}>{grp.label}</div>
            <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
              {["all", "approved", "pending", "rejected"].map((st) => {
                const dlKey = `${grp.domain}_${st}`;
                return (
                  <button
                    key={st}
                    type="button"
                    className="btn btn-outline btn-sm"
                    disabled={downloading[dlKey]}
                    onClick={() => handleRosterPdf(grp.domain, st)}
                    style={{ fontSize: 11.5, padding: "4px 10px", textTransform: "capitalize" }}
                  >
                    <FiDownload size={11} /> {downloading[dlKey] ? "..." : st}
                  </button>
                );
              })}
            </div>
          </div>
        ))}
      </div>

      <div className="grid-cards">
        {reportCards.map((rc, i) => (
          <motion.div
            key={rc.key}
            initial={{ opacity: 0, y: 16 }}
            animate={{ opacity: 1, y: 0 }}
            transition={{ delay: i * 0.05 }}
            className="glass-card float-card"
            style={{
              padding: "24px",
              borderRadius: "22px",
              display: "flex",
              flexDirection: "column",
            }}
          >
            <div style={{ display: "flex", alignItems: "center", gap: 14, marginBottom: 14 }}>
              <div
                style={{
                  width: 48,
                  height: 48,
                  borderRadius: 14,
                  background: `${rc.color}24`,
                  color: rc.color,
                  display: "flex",
                  alignItems: "center",
                  justifyContent: "center",
                  flexShrink: 0,
                }}
              >
                <rc.icon size={24} />
              </div>
              <div>
                <h3 style={{ fontSize: 16, fontWeight: 700, margin: "0 0 2px" }}>{rc.title}</h3>
                <span className="badge badge-info" style={{ fontSize: 11 }}>
                  Official PDF Report
                </span>
              </div>
            </div>

            <p style={{ fontSize: 13.5, color: "var(--text-secondary)", lineHeight: 1.5, marginBottom: 20, flex: 1 }}>
              {rc.desc}
            </p>

            <div style={{ display: "flex", gap: 8, alignItems: "center" }}>
              {/* Primary Action: Configure & Preview */}
              <button
                type="button"
                className="btn btn-primary btn-sm"
                style={{
                  flex: "1 1 auto",
                  justifyContent: "center",
                  gap: 6,
                  fontWeight: 700,
                  borderRadius: 10,
                }}
                onClick={() => setActiveConfigReport(rc)}
              >
                <FiSliders size={14} /> Configure & Preview
              </button>

              {/* Quick Direct PDF Download */}
              <button
                type="button"
                className="btn btn-outline btn-sm"
                style={{
                  padding: "0 12px",
                  borderRadius: 10,
                  display: "flex",
                  alignItems: "center",
                  gap: 5,
                  fontWeight: 600,
                  fontSize: 12,
                }}
                title="Quick Download Standard Official PDF Document"
                disabled={downloading[rc.key]}
                onClick={() => handleQuickDownload(rc.key, rc.fetchDataFn, rc.defaultTitle, rc.defaultSubtitle)}
              >
                <FiFileText size={13} /> {downloading[rc.key] ? "Generating..." : "Quick PDF"}
              </button>
            </div>
          </motion.div>
        ))}
      </div>

      {/* Interactive Report Config & Preview Modal */}
      {activeConfigReport && (
        <ReportConfigModal
          open={Boolean(activeConfigReport)}
          onClose={() => setActiveConfigReport(null)}
          reportKey={activeConfigReport.key}
          defaultTitle={activeConfigReport.defaultTitle}
          defaultSubtitle={activeConfigReport.defaultSubtitle}
          availableEvents={eventsList}
          availableColumns={activeConfigReport.availableColumns || []}
          availableStatuses={activeConfigReport.availableStatuses || []}
          defaultOrientation="landscape"
          fetchDataFn={activeConfigReport.fetchDataFn}
        />
      )}

      {/* Official Event Executive Report & PDF Modal */}
      <EventReportModal
        isOpen={Boolean(selectedEventReport && eventModalOpen)}
        eventId={selectedEventReport?.id}
        eventTitle={selectedEventReport?.title}
        onClose={() => setEventModalOpen(false)}
      />
    </PageTransition>
  );
}
