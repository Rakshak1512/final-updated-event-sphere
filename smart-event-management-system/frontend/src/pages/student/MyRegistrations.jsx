import { useEffect, useState, useMemo } from "react";
import { Link } from "react-router-dom";
import toast from "react-hot-toast";
import {
  FiDownload,
  FiXCircle,
  FiCalendar,
  FiMapPin,
  FiUsers,
  FiRefreshCw,
  FiAlertCircle,
  FiCheck,
  FiMaximize2,
  FiSearch,
  FiX,
  FiClipboard,
  FiEye,
  FiFileText,
  FiClock,
  FiExternalLink,
  FiTag,
  FiCheckCircle,
  FiStar,
} from "react-icons/fi";
import { BsQrCode } from "react-icons/bs";
import EmptyState from "../../components/ui/EmptyState.jsx";
import Modal from "../../components/ui/Modal.jsx";
import { SkeletonGrid } from "../../components/ui/Loader.jsx";
import { feedbackService, registrationService } from "../../api/services.js";
import { fileUrl, formatDate, statusBadgeClass } from "../../utils/format.js";
import QRCodeDisplay from "../../components/common/QRCodeDisplay.jsx";
import EventImage from "../../components/common/EventImage.jsx";
import { generateCustomReportPDF } from "../../utils/pdfReportGenerator.js";
import { useAuth } from "../../context/AuthContext.jsx";
import { useRealtime } from "../../context/RealtimeContext.jsx";
import BackButton from "../../components/common/BackButton.jsx";

// Helper functions for timeline filters
const isUpcoming = (ev, status) => {
  if (status === "cancelled") return false;
  if (!ev?.event_date) return false;
  try {
    const eventDate = new Date(ev.event_date);
    const today = new Date();
    today.setHours(0, 0, 0, 0);
    return eventDate >= today;
  } catch {
    return false;
  }
};

const isCompleted = (ev, status, checkedInAt) => {
  if (status === "cancelled") return false;
  if (status === "attended" || status === "completed" || Boolean(checkedInAt)) return true;
  if (!ev?.event_date) return false;
  try {
    const eventDate = new Date(ev.event_date);
    const today = new Date();
    today.setHours(0, 0, 0, 0);
    return eventDate < today;
  } catch {
    return false;
  }
};

export default function MyRegistrations() {
  const { user } = useAuth();
  const [regs, setRegs] = useState([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(false);
  const [errorMessage, setErrorMessage] = useState("");
  const [searchQuery, setSearchQuery] = useState("");
  const [statusFilter, setStatusFilter] = useState("all");
  const [qrModal, setQrModal] = useState(null);
  const [detailsModal, setDetailsModal] = useState(null);
  const [cancelTarget, setCancelTarget] = useState(null);
  const [cancelling, setCancelling] = useState(false);
  const [exportingReport, setExportingReport] = useState(false);
  const [reviewTarget, setReviewTarget] = useState(null);
  const [reviewRating, setReviewRating] = useState(5);
  const [reviewComment, setReviewComment] = useState("");
  const [reviewSubmitting, setReviewSubmitting] = useState(false);
  const [myFeedbacks, setMyFeedbacks] = useState([]);
  const { addListener } = useRealtime();

  const load = () => {
    setLoading(true);
    setError(false);
    setErrorMessage("");

    registrationService
      .my()
      .then(({ data }) => {
        setRegs(Array.isArray(data) ? data : (data?.registrations || []));
      })
      .catch((err) => {
        console.error("My Registrations load error:", err);
        setError(true);
        setErrorMessage(
          err.response?.data?.detail ||
          "Unable to connect to the EventSphere server. Please verify your connection."
        );
      })
      .finally(() => setLoading(false));
  };

  useEffect(() => {
    load();
  }, []);

  useEffect(() => {
    feedbackService.getMyFeedbacks()
      .then(({ data }) => setMyFeedbacks(Array.isArray(data) ? data : []))
      .catch((err) => console.error("Could not load submitted reviews:", err));
  }, []);

  const submitEventReview = async () => {
    const eventId = Number(reviewTarget?.event_id || reviewTarget?.event?.id);
    if (!Number.isFinite(eventId) || eventId <= 0) {
      toast.error("This registration is missing its event ID.");
      return;
    }
    const existing = myFeedbacks.find((item) => Number(item.event_id) === eventId);
    setReviewSubmitting(true);
    try {
      if (existing?.id) {
        const { data } = await feedbackService.update(existing.id, {
          rating: reviewRating,
          comment: reviewComment.trim(),
        });
        setMyFeedbacks((previous) => [data, ...previous.filter((item) => Number(item.event_id) !== eventId)]);
        toast.success("Your review has been updated.");
      } else {
        const { data } = await feedbackService.submit({
          event_id: eventId,
          rating: reviewRating,
          comment: reviewComment.trim(),
        });
        setMyFeedbacks((previous) => [data, ...previous.filter((item) => Number(item.event_id) !== eventId)]);
        toast.success("Thanks! Your event review has been submitted.");
      }
      setReviewTarget(null);
      setReviewComment("");
      setReviewRating(5);
    } catch (err) {
      toast.error(err?.response?.data?.detail || err?.message || "Could not save your review.");
    } finally {
      setReviewSubmitting(false);
    }
  };

  const deleteEventReview = async () => {
    const eventId = Number(reviewTarget?.event_id || reviewTarget?.event?.id);
    const existing = myFeedbacks.find((item) => Number(item.event_id) === eventId);
    if (!existing?.id) return;
    setReviewSubmitting(true);
    try {
      await feedbackService.remove(existing.id);
      setMyFeedbacks((previous) => previous.filter((item) => Number(item.event_id) !== eventId));
      setReviewTarget(null);
      setReviewComment("");
      setReviewRating(5);
      toast.success("Your review has been deleted.");
    } catch (err) {
      toast.error(err?.response?.data?.detail || "Could not delete your review.");
    } finally {
      setReviewSubmitting(false);
    }
  };

  const reviewedEventIds = new Set(myFeedbacks.map((item) => Number(item.event_id)));

  // Real-time synchronization for student's registrations
  useEffect(() => {
    const remove = addListener((msg) => {
      if (
        msg.type === "REGISTRATION_STATUS_CHANGED" ||
        msg.type === "SEAT_ASSIGNED" ||
        msg.type === "SEAT_REASSIGNED" ||
        msg.type === "ATTENDANCE_CHECKED_IN"
      ) {
        registrationService
          .my()
          .then(({ data }) => setRegs(Array.isArray(data) ? data : []))
          .catch(() => {});
      }
    });
    return () => remove();
  }, [addListener]);

  const handleCancel = async () => {
    if (!cancelTarget) return;
    setCancelling(true);

    try {
      await registrationService.cancel(cancelTarget.id);
      toast.success("Registration cancelled successfully");
      setCancelTarget(null);
      if (detailsModal?.id === cancelTarget.id) {
        setDetailsModal(null);
      }
      load();
    } catch (err) {
      toast.error(
        err.response?.data?.detail ||
          "Could not cancel registration"
      );
    } finally {
      setCancelling(false);
    }
  };

  const handleDownloadSlip = async (registrationId) => {
    try {
      await registrationService.downloadSlip(registrationId);
      toast.success("Registration slip downloaded!");
    } catch (err) {
      console.error("Slip download error:", err);
      let detailMsg = "Failed to download registration slip";
      if (err.response?.data) {
        if (typeof err.response.data === "string") {
          detailMsg = err.response.data;
        } else if (err.response.data instanceof Blob) {
          try {
            const text = await err.response.data.text();
            const parsed = JSON.parse(text);
            detailMsg = parsed.detail || detailMsg;
          } catch {
            // fallback
          }
        } else if (err.response.data.detail) {
          detailMsg = err.response.data.detail;
        }
      } else if (err.message) {
        detailMsg = err.message;
      }
      toast.error(detailMsg);
    }
  };

  // Official PDF Registration Report for the student
  const handleDownloadReportPDF = async () => {
    if (!filteredRegs || filteredRegs.length === 0) {
      toast.error("No registration records found for current filter.");
      return;
    }
    setExportingReport(true);

    try {
      const headers = [
        "S.No",
        "Event Title",
        "Event Date & Time",
        "Venue",
        "Ticket Code",
        "Status",
        "Registered On",
      ];

      const rows = filteredRegs.map((r, idx) => {
        const ev = r.event || {};
        const isAttended = r.status === "attended" || r.status === "completed" || Boolean(r.checked_in_at);
        const statusLabel = isAttended
          ? "ATTENDED"
          : (r.status || "registered").toUpperCase();

        const dateTime = `${formatDate(ev.event_date)}${ev.event_time ? ` · ${ev.event_time}` : ""}`;
        return [
          idx + 1,
          ev.title || "Campus Event",
          dateTime,
          ev.venue || "Campus Venue",
          r.ticket_code || `REG-${r.id}`,
          statusLabel,
          formatDate(r.registered_at),
        ];
      });

      const attendedCount = filteredRegs.filter(
        (r) => r.status === "attended" || r.status === "completed" || Boolean(r.checked_in_at)
      ).length;

      const upcomingCount = filteredRegs.filter((r) => isUpcoming(r.event, (r.status || "").toLowerCase())).length;

      await generateCustomReportPDF({
        title: "My Event Registrations Report",
        subtitle: `Official Registration Roster — ${user?.name || "Student"}`,
        headers,
        rows,
        orientation: "landscape",
        includeSummary: true,
        summaryCards: [
          { label: "Total Registrations", value: filteredRegs.length, color: [79, 70, 229] },
          { label: "Upcoming Events", value: upcomingCount, color: [16, 185, 129] },
          { label: "Attended Events", value: attendedCount, color: [139, 92, 246] },
        ],
        metadata: [
          { label: "Student Name", value: user?.name || "Student" },
          { label: "Register No", value: user?.registration_number || user?.email || "N/A" },
          { label: "Department", value: user?.department || "General" },
          { label: "Active Filter", value: statusFilter.toUpperCase() },
        ],
        filename: `EventSphere_My_Registrations_${new Date().toISOString().split("T")[0]}.pdf`,
      });

      toast.success("Official Registration Report PDF downloaded!");
    } catch (err) {
      console.error("Failed to generate registrations report PDF:", err);
      toast.error("Could not generate registrations PDF report.");
    } finally {
      setExportingReport(false);
    }
  };

  const filteredRegs = useMemo(() => {
    return regs.filter((r) => {
      const ev = r.event || {};
      const rawStatus = (r.status || "registered").toLowerCase();

      if (statusFilter === "upcoming") {
        if (!isUpcoming(ev, rawStatus)) return false;
      } else if (statusFilter === "completed") {
        if (!isCompleted(ev, rawStatus, r.checked_in_at)) return false;
      } else if (statusFilter === "cancelled") {
        if (rawStatus !== "cancelled") return false;
      } else if (statusFilter === "approved") {
        if (rawStatus !== "approved") return false;
      } else if (statusFilter === "pending") {
        if (rawStatus !== "pending" && rawStatus !== "registered") return false;
      }

      if (!searchQuery.trim()) return true;
      const q = searchQuery.trim().toLowerCase();
      const title = (ev.title || "").toLowerCase();
      const cat = (ev.category || "").toLowerCase();
      const venue = (ev.venue || "").toLowerCase();
      const ticket = (r.ticket_code || "").toLowerCase();
      const statusStr = rawStatus;

      return title.includes(q) || cat.includes(q) || venue.includes(q) || ticket.includes(q) || statusStr.includes(q);
    });
  }, [regs, statusFilter, searchQuery]);

  const tabCounts = useMemo(() => {
    return {
      all: regs.length,
      upcoming: regs.filter((r) => isUpcoming(r.event, (r.status || "").toLowerCase())).length,
      completed: regs.filter((r) => isCompleted(r.event, (r.status || "").toLowerCase(), r.checked_in_at)).length,
      cancelled: regs.filter((r) => (r.status || "").toLowerCase() === "cancelled").length,
    };
  }, [regs]);

  return (
    <div>
      <div style={{ marginBottom: 14 }}>
        <BackButton fallback="/student/dashboard" label="Back to Dashboard" />
      </div>

      <div
        style={{
          display: "flex",
          justifyContent: "space-between",
          alignItems: "flex-start",
          flexWrap: "wrap",
          gap: 12,
          marginBottom: 20,
        }}
      >
        <div>
          <h1 className="page-title">My Registrations</h1>
          <p className="page-subtitle" style={{ marginBottom: 0 }}>
            Track your campus event registrations, digital QR passes, and downloadable slips.
          </p>
        </div>

        <div style={{ display: "flex", gap: 10, alignItems: "center", flexWrap: "wrap" }}>
          {regs.length > 0 && (
            <div style={{ position: "relative", minWidth: 0, width: "100%", maxWidth: 300 }}>
              <input
                className="form-input"
                style={{ padding: "8px 34px 8px 34px", fontSize: 13 }}
                placeholder="Search by event, ticket, venue..."
                value={searchQuery}
                onChange={(e) => setSearchQuery(e.target.value)}
              />
              <FiSearch
                size={14}
                style={{
                  position: "absolute",
                  left: 12,
                  top: "50%",
                  transform: "translateY(-50%)",
                  color: "var(--text-muted)",
                }}
              />
              {searchQuery && (
                <button
                  type="button"
                  onClick={() => setSearchQuery("")}
                  style={{
                    position: "absolute",
                    right: 12,
                    top: "50%",
                    transform: "translateY(-50%)",
                    background: "none",
                    border: "none",
                    color: "var(--text-muted)",
                    cursor: "pointer",
                    padding: 2,
                  }}
                  title="Clear search"
                >
                  <FiX size={14} />
                </button>
              )}
            </div>
          )}

          {regs.length > 0 && (
            <button
              type="button"
              className="btn btn-outline btn-sm"
              onClick={handleDownloadReportPDF}
              disabled={exportingReport || filteredRegs.length === 0}
              title="Download filtered registrations summary as official PDF document"
              style={{ display: "inline-flex", alignItems: "center", gap: 6 }}
            >
              <FiFileText size={13} /> {exportingReport ? "Generating..." : "Download Report (PDF)"}
            </button>
          )}

          <button
            type="button"
            className="btn btn-outline btn-sm"
            onClick={load}
            disabled={loading}
            style={{ display: "inline-flex", alignItems: "center", gap: 6 }}
          >
            <FiRefreshCw className={loading ? "spin" : ""} size={13} /> Refresh
          </button>
        </div>
      </div>

      {/* Filter Tabs: All, Upcoming, Completed, Cancelled */}
      {regs.length > 0 && (
        <div
          style={{
            display: "flex",
            gap: 8,
            overflowX: "auto",
            paddingBottom: 14,
            marginBottom: 16,
          }}
        >
          {[
            { key: "all", label: "All Registrations", count: tabCounts.all },
            { key: "upcoming", label: "Upcoming", count: tabCounts.upcoming },
            { key: "completed", label: "Completed", count: tabCounts.completed },
            { key: "cancelled", label: "Cancelled", count: tabCounts.cancelled },
          ].map((tab) => (
            <button
              key={tab.key}
              type="button"
              className={`btn btn-sm ${statusFilter === tab.key ? "btn-primary" : "btn-outline"}`}
              onClick={() => setStatusFilter(tab.key)}
              style={{ borderRadius: 999, fontSize: 12.5 }}
            >
              {tab.label} ({tab.count})
            </button>
          ))}
        </div>
      )}

      {loading ? (
        <div>
          <div
            style={{
              textAlign: "center",
              padding: "20px 0 10px",
              color: "var(--text-secondary)",
              fontSize: 14,
            }}
          >
            Loading your registrations...
          </div>
          <SkeletonGrid count={4} />
        </div>
      ) : error ? (
        <div
          className="glass-card"
          style={{
            padding: "40px 24px",
            textAlign: "center",
            maxWidth: 480,
            margin: "40px auto",
            borderRadius: 20,
          }}
        >
          <div
            style={{
              width: 52,
              height: 52,
              borderRadius: "50%",
              background: "rgba(239, 68, 68, 0.12)",
              color: "#ef4444",
              display: "flex",
              alignItems: "center",
              justifyContent: "center",
              margin: "0 auto 16px",
            }}
          >
            <FiAlertCircle size={24} />
          </div>
          <h3 style={{ fontSize: 18, marginBottom: 8, fontWeight: 700 }}>
            Failed to Load Registrations
          </h3>
          <p style={{ fontSize: 14, color: "var(--text-secondary)", marginBottom: 20 }}>
            {errorMessage || "Unable to connect to the EventSphere server. Please verify your connection."}
          </p>
          <div style={{ display: "flex", gap: 10, justifyContent: "center", flexWrap: "wrap" }}>
            <button
              type="button"
              className="btn btn-primary"
              onClick={load}
              style={{ display: "inline-flex", alignItems: "center", gap: 6 }}
            >
              <FiRefreshCw size={14} /> Try Again
            </button>
            <button
              type="button"
              className="btn btn-outline"
              onClick={() => window.location.reload()}
            >
              Reload Page
            </button>
            <Link to="/student/dashboard" className="btn btn-outline">
              Return to Home
            </Link>
          </div>
        </div>
      ) : regs.length === 0 ? (
        <EmptyState
          icon={<FiClipboard size={26} />}
          title="No registrations yet"
          message="You haven't registered for any events yet. Explore upcoming campus events and join the action!"
          action={
            <Link to="/student/events" className="btn btn-primary" style={{ marginTop: 8, display: "inline-flex", alignItems: "center", gap: 6 }}>
              <FiCalendar /> Browse Events
            </Link>
          }
        />
      ) : filteredRegs.length === 0 ? (
        <div className="glass-card" style={{ padding: 40, textAlign: "center", borderRadius: 20 }}>
          <p style={{ color: "var(--text-secondary)", margin: "0 0 12px" }}>
            No registrations matched your search or active filter.
          </p>
          <button
            type="button"
            className="btn btn-outline btn-sm"
            onClick={() => {
              setSearchQuery("");
              setStatusFilter("all");
            }}
          >
            Reset Filters
          </button>
        </div>
      ) : (
        <div className="grid-responsive">
          {filteredRegs.map((r, index) => {
            const ev = r.event || {};
            const rawStatus = (r.status || "registered").toLowerCase();
            const isCancelled = rawStatus === "cancelled";
            const isAttended = rawStatus === "attended" || rawStatus === "completed" || Boolean(r.checked_in_at);
            const regKey = r.id || r.ticket_code || `reg-${index}`;

            return (
              <div
                key={regKey}
                className="glass-card"
                style={{
                  padding: 0,
                  overflow: "hidden",
                  display: "flex",
                  flexDirection: "column",
                  opacity: isCancelled ? 0.65 : 1,
                  borderRadius: 20,
                  transition: "all 0.2s ease",
                  border: isAttended
                    ? "1px solid rgba(16, 185, 129, 0.35)"
                    : isCancelled
                    ? "1px solid rgba(239, 68, 68, 0.2)"
                    : "1px solid rgba(139, 92, 246, 0.2)",
                  background: isAttended
                    ? "linear-gradient(180deg, var(--bg-elevated) 0%, rgba(16, 185, 129, 0.04) 100%)"
                    : "var(--bg-elevated)",
                }}
              >
                {/* Event Image Banner with Category Badge */}
                <div style={{ position: "relative", width: "100%", height: 140 }}>
                  <EventImage
                    event={ev}
                    height="100%"
                    width="100%"
                    style={{ width: "100%", height: "100%", objectFit: "cover" }}
                  />
                  {ev.category && (
                    <div
                      style={{
                        position: "absolute",
                        top: 10,
                        left: 10,
                        background: "rgba(15, 23, 42, 0.8)",
                        backdropFilter: "blur(8px)",
                        color: "#c084fc",
                        border: "1px solid rgba(139, 92, 246, 0.3)",
                        padding: "3px 8px",
                        borderRadius: 8,
                        fontSize: 11,
                        fontWeight: 700,
                        textTransform: "uppercase",
                      }}
                    >
                      {ev.category}
                    </div>
                  )}

                  <span
                    style={{
                      position: "absolute",
                      top: 10,
                      right: 10,
                      fontSize: 11,
                      fontWeight: 700,
                      color: "#fff",
                      fontFamily: "monospace",
                      background: "rgba(15, 23, 42, 0.85)",
                      backdropFilter: "blur(8px)",
                      border: "1px solid rgba(255, 255, 255, 0.15)",
                      padding: "3px 8px",
                      borderRadius: 8,
                    }}
                  >
                    #{r.ticket_code || `REG-${r.id || index}`}
                  </span>
                </div>

                <div style={{ padding: 20, display: "flex", flexDirection: "column", flex: 1 }}>
                  {/* Status Badges */}
                  <div
                    style={{
                      display: "flex",
                      justifyContent: "space-between",
                      alignItems: "center",
                      gap: 8,
                      marginBottom: 10,
                      flexWrap: "wrap",
                    }}
                  >
                    <div style={{ display: "flex", gap: 6, alignItems: "center", flexWrap: "wrap" }}>
                      <span className={`badge ${statusBadgeClass(rawStatus)}`}>
                        {rawStatus.toUpperCase()}
                      </span>
                      {isAttended && (
                        <span className="badge badge-success" style={{ display: "inline-flex", alignItems: "center", gap: 4 }}>
                          <FiCheck size={11} /> ATTENDED
                        </span>
                      )}
                    </div>

                    <span style={{ fontSize: 11.5, color: "var(--text-muted)" }}>
                      Registered: {formatDate(r.registered_at)}
                    </span>
                  </div>

                  <h3 style={{ fontSize: 17, marginBottom: 8, fontWeight: 700, lineHeight: 1.3 }}>
                    {ev.title || "Campus Event"}
                  </h3>

                  {/* Team Tag if part of a team */}
                  {r.team_name && (
                    <div
                      style={{
                        display: "inline-flex",
                        alignItems: "center",
                        gap: 6,
                        background: "rgba(139, 92, 246, 0.12)",
                        color: "#8b5cf6",
                        padding: "4px 10px",
                        borderRadius: 8,
                        fontSize: 12,
                        fontWeight: 600,
                        marginBottom: 10,
                        width: "fit-content",
                      }}
                    >
                      <FiUsers size={13} />
                      <span>Team: {r.team_name}</span>
                      {r.team_role && (
                        <span style={{ opacity: 0.75, fontSize: 11 }}>({r.team_role})</span>
                      )}
                    </div>
                  )}

                  <div
                    style={{
                      fontSize: 13,
                      color: "var(--text-secondary)",
                      display: "flex",
                      flexDirection: "column",
                      gap: 6,
                      marginBottom: 16,
                    }}
                  >
                    <span style={{ display: "flex", alignItems: "center", gap: 6 }}>
                      <FiCalendar size={14} style={{ color: "#8b5cf6", flexShrink: 0 }} />{" "}
                      <span>{formatDate(ev.event_date)} {ev.event_time ? `· ${ev.event_time}` : ""}</span>
                    </span>
                    <span style={{ display: "flex", alignItems: "center", gap: 6 }}>
                      <FiMapPin size={14} style={{ color: "#8b5cf6", flexShrink: 0 }} />{" "}
                      <span>{ev.venue || "Campus Venue"}</span>
                    </span>
                  </div>

                  {/* Actions Bar */}
                  <div
                    style={{
                      marginTop: "auto",
                      display: "flex",
                      gap: 6,
                      flexWrap: "wrap",
                      paddingTop: 12,
                      borderTop: "1px solid var(--border-color)",
                    }}
                  >
                    <button
                      type="button"
                      className="btn btn-outline btn-sm"
                      style={{ flex: 1, minWidth: "90px", display: "inline-flex", alignItems: "center", justifyContent: "center", gap: 5 }}
                      onClick={() => setDetailsModal(r)}
                      title="View Registration & Event Details"
                    >
                      <FiEye size={13} /> Details
                    </button>

                    <button
                      type="button"
                      className="btn btn-primary btn-sm"
                      style={{ flex: 1, minWidth: "95px", display: "inline-flex", alignItems: "center", justifyContent: "center", gap: 5 }}
                      onClick={() => setQrModal(r)}
                      disabled={isCancelled}
                      title="View QR Ticket Pass"
                    >
                      <BsQrCode size={13} /> QR Pass
                    </button>

                    <button
                      type="button"
                      className="btn btn-outline btn-sm"
                      onClick={() => handleDownloadSlip(r.id)}
                      title="Download Official PDF Slip"
                      disabled={isCancelled}
                      style={{ display: "inline-flex", alignItems: "center", gap: 5 }}
                    >
                      <FiDownload size={13} /> Slip
                    </button>

                    {!isCancelled && (() => {
                      const evIdNum = Number(r.event_id || ev.id);
                      const existingRev = myFeedbacks.find((item) => Number(item.event_id) === evIdNum);
                      return existingRev ? (
                        <button
                          type="button"
                          className="btn btn-outline btn-sm"
                          onClick={() => {
                            setReviewTarget(r);
                            setReviewRating(Number(existingRev.rating) || 5);
                            setReviewComment(existingRev.comment || "");
                          }}
                          style={{ display: "inline-flex", alignItems: "center", gap: 5, color: "#10b981", borderColor: "rgba(16,185,129,0.4)" }}
                          title="Edit or delete your submitted review"
                        >
                          <FiStar size={13} /> Edit Review
                        </button>
                      ) : (
                        <button
                          type="button"
                          className="btn btn-outline btn-sm"
                          onClick={() => {
                            setReviewTarget(r);
                            setReviewRating(5);
                            setReviewComment("");
                          }}
                          style={{ display: "inline-flex", alignItems: "center", gap: 5 }}
                          title="Rate and review this event"
                        >
                          <FiStar size={13} /> Review
                        </button>
                      );
                    })()}

                    {!isCancelled && !isAttended && isUpcoming(ev, rawStatus) && (
                      <button
                        type="button"
                        className="btn btn-sm"
                        style={{
                          background: "rgba(220, 38, 38, 0.1)",
                          color: "var(--danger)",
                        }}
                        onClick={() => setCancelTarget(r)}
                        title="Cancel Registration"
                      >
                        <FiXCircle size={14} />
                      </button>
                    )}
                  </div>
                </div>
              </div>
            );
          })}
        </div>
      )}

      {/* VIEW DETAILS MODAL */}
      <Modal
        open={Boolean(detailsModal)}
        onClose={() => setDetailsModal(null)}
        title="Registration & Event Details"
        width={560}
      >
        {detailsModal && (
          <div>
            <div style={{ borderRadius: 14, overflow: "hidden", height: 160, marginBottom: 16 }}>
              <EventImage
                event={detailsModal.event}
                height="100%"
                width="100%"
                style={{ width: "100%", height: "100%", objectFit: "cover" }}
              />
            </div>

            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 10, marginBottom: 12 }}>
              <h3 style={{ fontSize: 19, fontWeight: 800, margin: 0 }}>
                {detailsModal.event?.title || "Campus Event"}
              </h3>
              <span className={`badge ${statusBadgeClass(detailsModal.status)}`}>
                {(detailsModal.status || "registered").toUpperCase()}
              </span>
            </div>

            {detailsModal.event?.description && (
              <p style={{ fontSize: 13.5, color: "var(--text-secondary)", lineHeight: 1.5, marginBottom: 16 }}>
                {detailsModal.event.description}
              </p>
            )}

            <div
              style={{
                background: "rgba(139, 92, 246, 0.06)",
                border: "1px solid rgba(139, 92, 246, 0.18)",
                borderRadius: 14,
                padding: "14px 16px",
                display: "flex",
                flexDirection: "column",
                gap: 8,
                fontSize: 13,
                marginBottom: 20,
              }}
            >
              <div style={{ display: "flex", justifyContent: "space-between" }}>
                <span style={{ color: "var(--text-muted)" }}>Ticket Code:</span>
                <span style={{ fontWeight: 700, color: "#8b5cf6", fontFamily: "monospace" }}>
                  #{detailsModal.ticket_code}
                </span>
              </div>
              <div style={{ display: "flex", justifyContent: "space-between" }}>
                <span style={{ color: "var(--text-muted)" }}>Registration ID:</span>
                <span style={{ fontWeight: 600 }}>#{detailsModal.id}</span>
              </div>
              <div style={{ display: "flex", justifyContent: "space-between" }}>
                <span style={{ color: "var(--text-muted)" }}>Registered On:</span>
                <span>{formatDate(detailsModal.registered_at)}</span>
              </div>
              <div style={{ display: "flex", justifyContent: "space-between" }}>
                <span style={{ color: "var(--text-muted)" }}>Event Date:</span>
                <span>{formatDate(detailsModal.event?.event_date)} {detailsModal.event?.event_time ? `· ${detailsModal.event.event_time}` : ""}</span>
              </div>
              <div style={{ display: "flex", justifyContent: "space-between" }}>
                <span style={{ color: "var(--text-muted)" }}>Venue:</span>
                <span>{detailsModal.event?.venue || "Campus Venue"}</span>
              </div>
              {detailsModal.team_name && (
                <div style={{ display: "flex", justifyContent: "space-between" }}>
                  <span style={{ color: "var(--text-muted)" }}>Team Name:</span>
                  <span style={{ color: "#8b5cf6", fontWeight: 600 }}>{detailsModal.team_name} ({detailsModal.team_role || "Member"})</span>
                </div>
              )}
              {detailsModal.checked_in_at && (
                <div style={{ display: "flex", justifyContent: "space-between" }}>
                  <span style={{ color: "var(--text-muted)" }}>Checked In:</span>
                  <span style={{ color: "var(--success)", fontWeight: 600 }}>{formatDate(detailsModal.checked_in_at)}</span>
                </div>
              )}
            </div>

            <div style={{ display: "flex", gap: 10, flexWrap: "wrap", justifyContent: "space-between" }}>
              <Link
                to={`/student/events/${detailsModal.event_id || detailsModal.event?.id}`}
                className="btn btn-outline btn-sm"
                style={{ display: "inline-flex", alignItems: "center", gap: 6 }}
              >
                <FiExternalLink size={13} /> View Full Event Page
              </Link>

              <div style={{ display: "flex", gap: 8 }}>
                <button
                  type="button"
                  className="btn btn-primary btn-sm"
                  onClick={() => {
                    const target = detailsModal;
                    setDetailsModal(null);
                    setQrModal(target);
                  }}
                  disabled={detailsModal.status === "cancelled"}
                  style={{ display: "inline-flex", alignItems: "center", gap: 6 }}
                >
                  <BsQrCode size={13} /> View QR
                </button>
                <button
                  type="button"
                  className="btn btn-outline btn-sm"
                  onClick={() => handleDownloadSlip(detailsModal.id)}
                  disabled={detailsModal.status === "cancelled"}
                  style={{ display: "inline-flex", alignItems: "center", gap: 6 }}
                >
                  <FiDownload size={13} /> PDF Slip
                </button>
              </div>
            </div>
          </div>
        )}
      </Modal>

      {/* QR PASS MODAL */}
      <Modal
        open={Boolean(qrModal)}
        onClose={() => setQrModal(null)}
        title="Event Ticket Pass & QR Code"
        width={440}
      >
        {qrModal && (
          <div style={{ textAlign: "center" }}>
            {/* White QR Code container */}
            <div
              style={{
                width: 220,
                height: 220,
                margin: "0 auto 16px",
                padding: 10,
                borderRadius: 16,
                background: "#ffffff",
                boxShadow: "0 8px 24px rgba(0,0,0,0.25)",
                display: "flex",
                alignItems: "center",
                justifyContent: "center",
              }}
            >
              <QRCodeDisplay
                registration={qrModal}
                ticketCode={qrModal.ticket_code}
                size={200}
                alt={`QR Ticket Pass - ${qrModal.ticket_code || qrModal.id}`}
              />
            </div>

            <h3 style={{ fontWeight: 800, fontSize: 17, marginBottom: 4 }}>
              {qrModal.event?.title || "Campus Event"}
            </h3>

            <div
              style={{
                background: "rgba(139, 92, 246, 0.08)",
                border: "1px solid rgba(139, 92, 246, 0.2)",
                borderRadius: 12,
                padding: "10px 14px",
                margin: "12px 0 18px",
                fontSize: 13,
                textAlign: "left",
                display: "flex",
                flexDirection: "column",
                gap: 5,
              }}
            >
              <div style={{ display: "flex", justifyContent: "space-between" }}>
                <span style={{ color: "var(--text-secondary)" }}>Ticket Code:</span>
                <span style={{ fontWeight: 700, color: "#8b5cf6", fontFamily: "monospace" }}>
                  #{qrModal.ticket_code || qrModal.id}
                </span>
              </div>
              <div style={{ display: "flex", justifyContent: "space-between" }}>
                <span style={{ color: "var(--text-secondary)" }}>Attendee:</span>
                <span style={{ fontWeight: 600, color: "var(--text-primary)" }}>
                  {qrModal.student?.name || user?.name || "Student"}
                </span>
              </div>
              {qrModal.team_name && (
                <div style={{ display: "flex", justifyContent: "space-between" }}>
                  <span style={{ color: "var(--text-secondary)" }}>Team:</span>
                  <span style={{ fontWeight: 600, color: "#8b5cf6" }}>
                    {qrModal.team_name} {qrModal.team_role ? `(${qrModal.team_role})` : ""}
                  </span>
                </div>
              )}
              <div style={{ display: "flex", justifyContent: "space-between" }}>
                <span style={{ color: "var(--text-secondary)" }}>Venue:</span>
                <span style={{ color: "var(--text-primary)" }}>
                  {qrModal.event?.venue || "Campus Venue"}
                </span>
              </div>
              <div style={{ display: "flex", justifyContent: "space-between" }}>
                <span style={{ color: "var(--text-secondary)" }}>Date & Time:</span>
                <span style={{ color: "var(--text-primary)" }}>
                  {formatDate(qrModal.event?.event_date)} {qrModal.event?.event_time ? `· ${qrModal.event?.event_time}` : ""}
                </span>
              </div>
            </div>

            <button
              type="button"
              className="btn btn-primary"
              style={{ width: "100%", display: "inline-flex", alignItems: "center", justifyContent: "center", gap: 8 }}
              onClick={() => handleDownloadSlip(qrModal.id)}
            >
              <FiDownload /> Download Slip (PDF)
            </button>
          </div>
        )}
      </Modal>

      <Modal
        open={Boolean(reviewTarget)}
        onClose={() => !reviewSubmitting && setReviewTarget(null)}
        title={`Review ${reviewTarget?.event?.title || "Event"}`}
        width={520}
      >
        <div style={{ display: "flex", flexDirection: "column", gap: 16 }}>
          <p style={{ color: "var(--text-secondary)", fontSize: 13, margin: 0 }}>
            Rate your experience. Faculty coordinators and administrators can see your rating and comment in the event review report.
          </p>
          <div>
            <label style={{ display: "block", fontWeight: 700, marginBottom: 8 }}>Your rating</label>
            <div role="radiogroup" aria-label="Event rating" style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
              {[1, 2, 3, 4, 5].map((rating) => (
                <button
                  key={rating}
                  type="button"
                  role="radio"
                  aria-checked={reviewRating === rating}
                  onClick={() => setReviewRating(rating)}
                  disabled={reviewSubmitting}
                  title={`${rating} out of 5 stars`}
                  style={{ border: "none", background: "transparent", cursor: "pointer", padding: 4, color: rating <= reviewRating ? "#f59e0b" : "var(--text-muted)", display: "flex", alignItems: "center", gap: 2 }}
                >
                  <FiStar size={25} fill={rating <= reviewRating ? "currentColor" : "none"} />
                </button>
              ))}
              <span style={{ alignSelf: "center", fontSize: 13, color: "var(--text-secondary)" }}>{reviewRating}/5</span>
            </div>
          </div>
          <div>
            <label htmlFor="event-review-comment" style={{ display: "block", fontWeight: 700, marginBottom: 8 }}>Comment (optional)</label>
            <textarea
              id="event-review-comment"
              className="form-input"
              rows={4}
              maxLength={1000}
              value={reviewComment}
              onChange={(e) => setReviewComment(e.target.value)}
              placeholder="What did you like? What could be improved?"
              disabled={reviewSubmitting}
              style={{ width: "100%", resize: "vertical" }}
            />
            <small style={{ color: "var(--text-muted)" }}>{reviewComment.length}/1000 characters</small>
          </div>
          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 10 }}>
            <div>
              {reviewedEventIds.has(Number(reviewTarget?.event_id || reviewTarget?.event?.id)) && (
                <button
                  type="button"
                  className="btn btn-outline btn-sm"
                  style={{ color: "var(--danger)", borderColor: "rgba(239,68,68,0.4)" }}
                  onClick={deleteEventReview}
                  disabled={reviewSubmitting}
                >
                  Delete Review
                </button>
              )}
            </div>
            <div style={{ display: "flex", gap: 10 }}>
              <button type="button" className="btn btn-outline" onClick={() => setReviewTarget(null)} disabled={reviewSubmitting}>Cancel</button>
              <button type="button" className="btn btn-primary" onClick={submitEventReview} disabled={reviewSubmitting}>
                {reviewSubmitting
                  ? "Saving..."
                  : reviewedEventIds.has(Number(reviewTarget?.event_id || reviewTarget?.event?.id))
                  ? "Update Review"
                  : "Submit Review"}
              </button>
            </div>
          </div>
        </div>
      </Modal>

      {/* CANCEL REGISTRATION MODAL */}
      <Modal
        open={Boolean(cancelTarget)}
        onClose={() => setCancelTarget(null)}
        title="Cancel Registration"
        width={440}
      >
        <p style={{ fontSize: 14, color: "var(--text-secondary)", marginBottom: 20 }}>
          Are you sure you want to cancel your registration for{" "}
          <strong>{cancelTarget?.event?.title}</strong>? This will release your seat back to the event capacity.
        </p>

        <div style={{ display: "flex", justifyContent: "flex-end", gap: 10 }}>
          <button
            type="button"
            className="btn btn-outline"
            onClick={() => setCancelTarget(null)}
            disabled={cancelling}
          >
            Keep Registration
          </button>
          <button
            type="button"
            className="btn btn-danger"
            onClick={handleCancel}
            disabled={cancelling}
          >
            {cancelling ? "Cancelling..." : "Yes, Cancel"}
          </button>
        </div>
      </Modal>
    </div>
  );
}