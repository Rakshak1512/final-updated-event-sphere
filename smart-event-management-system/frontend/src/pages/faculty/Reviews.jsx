import { useEffect, useMemo, useState } from "react";
import { Link } from "react-router-dom";
import toast from "react-hot-toast";
import { FiStar, FiMessageSquare, FiSearch, FiFileText, FiCalendar, FiRefreshCw, FiSliders, FiDownload } from "react-icons/fi";
import { eventService, feedbackService, registrationService } from "../../api/services.js";
import { SkeletonGrid } from "../../components/ui/Loader.jsx";
import EmptyState from "../../components/ui/EmptyState.jsx";
import BackButton from "../../components/common/BackButton.jsx";
import ReportConfigModal from "../../components/reports/ReportConfigModal.jsx";
import { useAuth } from "../../context/AuthContext.jsx";
import { useRealtime } from "../../context/RealtimeContext.jsx";
import { formatDate } from "../../utils/format.js";
import { generateCustomReportPDF } from "../../utils/pdfReportGenerator.js";

export default function FacultyReviews() {
  const { user } = useAuth();
  const { addListener } = useRealtime();
  const role = (user?.role || "").toLowerCase();
  const isAdmin = role === "admin";
  const isStudent = role === "student";
  const basePath = isAdmin ? "/admin" : isStudent ? "/student" : "/faculty";

  const [data, setData] = useState(null);
  const [myReviews, setMyReviews] = useState([]);
  const [myRegs, setMyRegs] = useState([]);
  const [loading, setLoading] = useState(true);
  const [selectedEventId, setSelectedEventId] = useState("all");
  const [ratingFilter, setRatingFilter] = useState("all");
  const [search, setSearch] = useState("");
  const [reportModalOpen, setReportModalOpen] = useState(false);
  const [downloadingPdf, setDownloadingPdf] = useState(false);
  const [downloadingEventId, setDownloadingEventId] = useState(null);

  // Student quick review composer
  const [composerEventId, setComposerEventId] = useState("");
  const [composerRating, setComposerRating] = useState(5);
  const [composerComment, setComposerComment] = useState("");
  const [submittingReview, setSubmittingReview] = useState(false);

  const load = (showLoader = true) => {
    if (showLoader) setLoading(true);
    if (isStudent) {
      Promise.all([
        feedbackService.getMyFeedbacks().then(({ data: fbs }) => fbs || []),
        registrationService.my().then(({ data: regs }) => regs || []),
      ])
        .then(([fbs, regs]) => {
          setMyReviews(Array.isArray(fbs) ? fbs : []);
          setMyRegs(Array.isArray(regs) ? regs : []);
        })
        .catch((err) => {
          if (showLoader) {
            toast.error(err?.response?.data?.detail || "Could not load your reviews.");
          }
        })
        .finally(() => {
          if (showLoader) setLoading(false);
        });
      return;
    }

    feedbackService
      .getFacultyFeedbacks()
      .then(({ data: res }) => setData(res))
      .catch((err) => {
        console.error("Failed to load event reviews:", err);
        if (showLoader) {
          toast.error(err?.response?.data?.detail || "Could not load event reviews.");
        }
      })
      .finally(() => {
        if (showLoader) setLoading(false);
      });
  };

  useEffect(() => {
    load(true);
  }, [isStudent]);

  useEffect(() => {
    const remove = addListener((msg) => {
      if (msg.type === "FEEDBACK_UPDATED" || msg.type === "EVENT_UPDATED" || msg.type === "REGISTRATION_CREATED") {
        load(false);
      }
    });
    return () => remove();
  }, [addListener, isStudent]);

  const eventsSummary = data?.events || [];
  const allReviews = isStudent ? myReviews : (data?.recent_feedback || []);
  const dist = data?.rating_distribution || { 5: 0, 4: 0, 3: 0, 2: 0, 1: 0 };
  const totalResponses = isStudent ? myReviews.length : (data?.total_responses ?? 0);

  const reviewableRegs = useMemo(() => {
    if (!isStudent) return [];
    const reviewedIds = new Set(myReviews.map((r) => String(r.event_id)));
    return myRegs.filter(
      (reg) =>
        ["approved", "attended", "confirmed", "completed"].includes((reg.status || "").toLowerCase()) &&
        !reviewedIds.has(String(reg.event_id))
    );
  }, [isStudent, myRegs, myReviews]);

  const handleStudentSubmit = async (e) => {
    e.preventDefault();
    if (!composerEventId) {
      toast.error("Please select an event to review.");
      return;
    }
    setSubmittingReview(true);
    try {
      await feedbackService.submit({
        event_id: Number(composerEventId),
        rating: Number(composerRating),
        comment: composerComment.trim() || undefined,
      });
      toast.success("Thank you! Your review has been published in real time.");
      setComposerComment("");
      setComposerRating(5);
      setComposerEventId("");
      load(false);
    } catch (err) {
      toast.error(err?.response?.data?.detail || "Could not submit review.");
    } finally {
      setSubmittingReview(false);
    }
  };

  const reviewReportColumns = [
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
    let rowsSource = allReviews;
    if (!isStudent) {
      const { data: latest } = await feedbackService.getFacultyFeedbacks();
      rowsSource = latest?.recent_feedback || allReviews;
    }
    let items = [...rowsSource];
    if (config.selectedEventId && config.selectedEventId !== "all") {
      items = items.filter((r) => String(r.event_id) === String(config.selectedEventId));
    }
    if (config.statusFilter && config.statusFilter !== "all") {
      items = items.filter((r) => String(r.rating) === String(config.statusFilter));
    }
    const activeCols = reviewReportColumns.filter((c) => config.selectedColumns.includes(c.key));
    const headers = activeCols.map((c) => c.label);
    const rows = items.map((r) => {
      const map = {
        event_title: r.event_title || `Event #${r.event_id}`,
        student_name: r.student_name || user?.name || "Student",
        reg_no: r.student_reg_no || user?.registration_number || "N/A",
        rating: `${r.rating}/5 ★`,
        comment: r.comment || r.comments || "No written comment provided.",
        created_at: r.created_at ? formatDate(r.created_at) : "—",
      };
      return activeCols.map((c) => map[c.key]);
    });
    const avg = items.length > 0 ? (items.reduce((acc, r) => acc + (Number(r.rating) || 0), 0) / items.length).toFixed(2) : "0.00";
    return {
      headers,
      rows,
      summaryCards: [
        { label: "Total Reviews", value: items.length, color: [79, 70, 229] },
        { label: "Average Rating", value: `${avg} / 5.0`, color: [245, 158, 11] },
      ],
      metadata: [
        { label: "Scope", value: config.selectedEventId === "all" ? "All Events" : `Event #${config.selectedEventId}` },
        { label: "Reviews Included", value: `${items.length} Entries` },
      ],
    };
  };

  const handleQuickDownloadPdf = async () => {
    setDownloadingPdf(true);
    try {
      const rep = await fetchReviewsReportData({
        selectedColumns: reviewReportColumns.map((c) => c.key),
        selectedEventId,
        statusFilter: ratingFilter,
      });
      await generateCustomReportPDF({
        title: "EventSphere Event Reviews & Feedback Report",
        subtitle: "Participant Ratings & Sentiment Summary",
        headers: rep.headers,
        rows: rep.rows,
        orientation: "landscape",
        includeSummary: true,
        summaryCards: rep.summaryCards,
        metadata: rep.metadata,
      });
      toast.success("Reviews PDF downloaded!");
    } catch (err) {
      toast.error("Failed to download reviews PDF.");
    } finally {
      setDownloadingPdf(false);
    }
  };

  const handleDownloadEventPdf = async (ev) => {
    setDownloadingEventId(ev.event_id);
    const toastId = toast.loading(`Generating PDF report for ${ev.event_title}...`);
    try {
      await eventService.downloadReportPdf(ev.event_id, ev.event_title || "Event");
      toast.success("Event Review PDF downloaded!", { id: toastId });
    } catch (err) {
      toast.error(err?.response?.data?.detail || "Failed to download event PDF.", { id: toastId });
    } finally {
      setDownloadingEventId(null);
    }
  };

  const filteredReviews = useMemo(() => {
    const q = search.trim().toLowerCase();
    return allReviews.filter((r) => {
      if (selectedEventId !== "all" && String(r.event_id) !== String(selectedEventId)) {
        return false;
      }
      if (ratingFilter !== "all" && Number(r.rating) !== Number(ratingFilter)) {
        return false;
      }
      if (!q) return true;
      return (
        (r.student_name || "").toLowerCase().includes(q) ||
        (r.student_reg_no || "").toLowerCase().includes(q) ||
        (r.event_title || "").toLowerCase().includes(q) ||
        (r.comment || r.comments || "").toLowerCase().includes(q)
      );
    });
  }, [allReviews, selectedEventId, ratingFilter, search]);

  return (
    <div>
      <div style={{ marginBottom: 14 }}>
        <BackButton fallback={`${basePath}/dashboard`} label="Back to Dashboard" />
      </div>

      <div className="section-head">
        <div>
          <h1 className="page-title">Event Reviews & Feedback</h1>
          <p className="page-subtitle" style={{ marginBottom: 0 }}>
            {isStudent
              ? "Rate your registered events and view all your submitted reviews in real time."
              : "Inspect verified student ratings, preview PDF reports, and download feedback summaries."}
          </p>
        </div>
        <div style={{ display: "flex", gap: 8, flexWrap: "wrap", alignItems: "center" }}>
          <span className="badge badge-info" style={{ fontSize: 11.5, padding: "5px 10px" }}>
            Format: PDF
          </span>
          <button
            type="button"
            className="btn btn-outline btn-sm"
            onClick={() => setReportModalOpen(true)}
            disabled={loading}
          >
            <FiSliders size={14} /> Preview & Export PDF
          </button>
          <button
            type="button"
            className="btn btn-primary btn-sm"
            onClick={handleQuickDownloadPdf}
            disabled={loading || downloadingPdf}
          >
            <FiDownload size={14} /> {downloadingPdf ? "Generating..." : "Download PDF"}
          </button>
          <button type="button" className="btn btn-outline btn-sm" onClick={() => load(true)} disabled={loading}>
            <FiRefreshCw size={14} className={loading ? "spin" : ""} /> Refresh
          </button>
        </div>
      </div>

      {isStudent && !loading && (
        <div className="glass-card" style={{ padding: 20, borderRadius: 18, marginBottom: 20 }}>
          <h3 style={{ fontSize: 15.5, fontWeight: 700, margin: "0 0 12px 0" }}>
            Submit an Event Review
          </h3>
          {reviewableRegs.length === 0 ? (
            <p style={{ margin: 0, fontSize: 13.5, color: "var(--text-muted)" }}>
              All of your registered events have already been reviewed, or register for an upcoming event to submit a review.
            </p>
          ) : (
            <form onSubmit={handleStudentSubmit} style={{ display: "grid", gap: 12 }}>
              <div style={{ display: "flex", gap: 12, flexWrap: "wrap" }}>
                <select
                  className="form-select"
                  value={composerEventId}
                  onChange={(e) => setComposerEventId(e.target.value)}
                  style={{ flex: "1 1 240px" }}
                >
                  <option value="">-- Select Registered Event --</option>
                  {reviewableRegs.map((reg) => (
                    <option key={reg.id} value={reg.event_id}>
                      {reg.event?.title || `Event #${reg.event_id}`}
                    </option>
                  ))}
                </select>
                <select
                  className="form-select"
                  value={composerRating}
                  onChange={(e) => setComposerRating(Number(e.target.value))}
                  style={{ width: 160 }}
                >
                  {[5, 4, 3, 2, 1].map((s) => (
                    <option key={s} value={s}>{s} Star{s > 1 ? "s" : ""}</option>
                  ))}
                </select>
              </div>
              <textarea
                className="form-input"
                rows={2}
                placeholder="Share your feedback about this event..."
                value={composerComment}
                onChange={(e) => setComposerComment(e.target.value)}
              />
              <div>
                <button type="submit" className="btn btn-primary btn-sm" disabled={submittingReview}>
                  {submittingReview ? "Submitting..." : "Publish Review"}
                </button>
              </div>
            </form>
          )}
        </div>
      )}

      {loading ? (
        <SkeletonGrid count={4} />
      ) : (
        <div style={{ display: "flex", flexDirection: "column", gap: 22 }}>
          {/* Top KPI & Rating Distribution */}
          <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(260px, 1fr))", gap: 16 }}>
            <div className="glass-card" style={{ padding: 22, borderRadius: 18 }}>
              <div style={{ fontSize: 13, color: "var(--text-secondary)", fontWeight: 600, marginBottom: 8 }}>
                Overall Rating
              </div>
              <div style={{ display: "flex", alignItems: "center", gap: 14 }}>
                <div style={{ fontSize: 38, fontWeight: 800, color: "#facc15", lineHeight: 1 }}>
                  {totalResponses > 0 ? Number(data?.average_rating || 0).toFixed(1) : "0.0"}
                </div>
                <div>
                  <div style={{ display: "flex", gap: 3, color: "#facc15", marginBottom: 4 }}>
                    {[1, 2, 3, 4, 5].map((star) => (
                      <FiStar
                        key={star}
                        size={16}
                        fill={totalResponses > 0 && star <= Math.round(data?.average_rating || 0) ? "#facc15" : "none"}
                      />
                    ))}
                  </div>
                  <div style={{ fontSize: 12.5, color: "var(--text-muted)" }}>
                    {totalResponses} total review{totalResponses === 1 ? "" : "s"} across {data?.total_events ?? 0} event{(data?.total_events ?? 0) === 1 ? "" : "s"}
                  </div>
                </div>
              </div>
            </div>

            <div className="glass-card" style={{ padding: 22, borderRadius: 18 }}>
              <div style={{ fontSize: 13, color: "var(--text-secondary)", fontWeight: 600, marginBottom: 10 }}>
                Star Rating Breakdown
              </div>
              <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
                {[5, 4, 3, 2, 1].map((star) => {
                  const cnt = dist[String(star)] ?? 0;
                  const pct = totalResponses > 0 ? Math.round((cnt / totalResponses) * 100) : 0;
                  return (
                    <div key={star} style={{ display: "flex", alignItems: "center", gap: 8, fontSize: 12 }}>
                      <span style={{ width: 28, fontWeight: 600, color: "#facc15" }}>{star} ★</span>
                      <div style={{ flex: 1, height: 6, borderRadius: 4, background: "rgba(255,255,255,0.08)", overflow: "hidden" }}>
                        <div style={{ width: `${pct}%`, height: "100%", background: "#facc15", borderRadius: 4 }} />
                      </div>
                      <span style={{ width: 28, textAlign: "right", color: "var(--text-muted)" }}>{cnt}</span>
                    </div>
                  );
                })}
              </div>
            </div>
          </div>

          {/* Per-Event Summary Cards */}
          {eventsSummary.length > 0 && (
            <div className="glass-card" style={{ padding: 20, borderRadius: 18 }}>
              <h3 style={{ fontSize: 15.5, fontWeight: 700, margin: "0 0 14px 0" }}>
                Events & Review Reports
              </h3>
              <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(240px, 1fr))", gap: 12 }}>
                {eventsSummary.map((ev) => (
                  <div
                    key={ev.event_id}
                    style={{
                      padding: "14px 16px",
                      borderRadius: 14,
                      background: "var(--bg-base)",
                      border: String(selectedEventId) === String(ev.event_id)
                        ? "1px solid #8b5cf6"
                        : "1px solid var(--border-color)",
                      display: "flex",
                      flexDirection: "column",
                      gap: 8,
                    }}
                  >
                    <div style={{ display: "flex", justifyContent: "space-between", alignItems: "flex-start", gap: 8 }}>
                      <div style={{ fontWeight: 700, fontSize: 14 }}>{ev.event_title}</div>
                      <span style={{ color: "#facc15", fontWeight: 700, fontSize: 13, whiteSpace: "nowrap" }}>
                        ★ {ev.total_responses > 0 ? Number(ev.average_rating || 0).toFixed(1) : "—"}
                      </span>
                    </div>
                    <div style={{ fontSize: 12, color: "var(--text-muted)", display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                      {ev.event_date && (
                        <span style={{ display: "inline-flex", alignItems: "center", gap: 4 }}>
                          <FiCalendar size={12} /> {formatDate(ev.event_date)}
                        </span>
                      )}
                      <span>· {ev.total_responses} review{ev.total_responses === 1 ? "" : "s"}</span>
                    </div>
                    <div style={{ display: "flex", gap: 8, marginTop: "auto", paddingTop: 4, flexWrap: "wrap" }}>
                      <button
                        type="button"
                        className="btn btn-outline btn-sm"
                        style={{ flex: 1 }}
                        onClick={() => setSelectedEventId(String(selectedEventId) === String(ev.event_id) ? "all" : String(ev.event_id))}
                      >
                        {String(selectedEventId) === String(ev.event_id) ? "Show All" : "Filter"}
                      </button>
                      <Link
                        to={`${basePath}/events/${ev.event_id}/report`}
                        state={{ from: `${basePath}/reviews` }}
                        className="btn btn-outline btn-sm"
                        style={{ color: "#a855f7", borderColor: "rgba(168, 85, 247, 0.4)", display: "inline-flex", alignItems: "center", gap: 5 }}
                      >
                        <FiFileText size={13} /> Preview
                      </Link>
                      <button
                        type="button"
                        className="btn btn-primary btn-sm"
                        disabled={downloadingEventId === ev.event_id}
                        onClick={() => handleDownloadEventPdf(ev)}
                        style={{ display: "inline-flex", alignItems: "center", gap: 5 }}
                      >
                        <FiDownload size={13} /> {downloadingEventId === ev.event_id ? "..." : "PDF"}
                      </button>
                    </div>
                  </div>
                ))}
              </div>
            </div>
          )}

          {/* Filters + Reviews Feed */}
          <div className="glass-card" style={{ padding: 22, borderRadius: 18 }}>
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", flexWrap: "wrap", gap: 12, marginBottom: 16 }}>
              <h3 style={{ fontSize: 16, fontWeight: 700, margin: 0, display: "flex", alignItems: "center", gap: 8 }}>
                <FiMessageSquare color="#8b5cf6" /> Participant Reviews ({filteredReviews.length})
              </h3>

              <div style={{ display: "flex", gap: 10, flexWrap: "wrap", alignItems: "center" }}>
                <select
                  className="form-select form-select-sm"
                  value={selectedEventId}
                  onChange={(e) => setSelectedEventId(e.target.value)}
                  style={{ width: "auto" }}
                >
                  <option value="all">All Events</option>
                  {eventsSummary.map((ev) => (
                    <option key={ev.event_id} value={String(ev.event_id)}>
                      {ev.event_title}
                    </option>
                  ))}
                </select>

                <select
                  className="form-select form-select-sm"
                  value={ratingFilter}
                  onChange={(e) => setRatingFilter(e.target.value)}
                  style={{ width: "auto" }}
                >
                  <option value="all">All Ratings</option>
                  {[5, 4, 3, 2, 1].map((s) => (
                    <option key={s} value={String(s)}>
                      {s} Stars
                    </option>
                  ))}
                </select>

                <div style={{ position: "relative" }}>
                  <FiSearch
                    size={14}
                    color="var(--text-muted)"
                    style={{ position: "absolute", left: 10, top: "50%", transform: "translateY(-50%)" }}
                  />
                  <input
                    type="text"
                    className="form-input form-input-sm"
                    placeholder="Search student or comment..."
                    value={search}
                    onChange={(e) => setSearch(e.target.value)}
                    style={{ paddingLeft: 30, width: 210 }}
                  />
                </div>
              </div>
            </div>

            {filteredReviews.length === 0 ? (
              <EmptyState
                title="No participant reviews found"
                message={
                  totalResponses === 0
                    ? "Students can submit reviews from My Registrations or the Event Details page after registering."
                    : "No reviews match the selected filters."
                }
              />
            ) : (
              <div style={{ display: "flex", flexDirection: "column", gap: 12 }}>
                {filteredReviews.map((rev, idx) => {
                  const text = rev.comment || rev.comments || "";
                  return (
                    <div
                      key={rev.id || idx}
                      style={{
                        padding: "14px 16px",
                        borderRadius: 12,
                        background: "var(--bg-base)",
                        border: "1px solid var(--border-color)",
                      }}
                    >
                      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "flex-start", gap: 12, flexWrap: "wrap", marginBottom: 6 }}>
                        <div>
                          <div style={{ fontWeight: 700, fontSize: 14 }}>
                            {rev.student_name || "Verified Student"}
                            {rev.student_reg_no && (
                              <span style={{ color: "var(--text-muted)", fontWeight: 500, fontSize: 12, marginLeft: 8 }}>
                                ({rev.student_reg_no})
                              </span>
                            )}
                          </div>
                          <div style={{ fontSize: 12, color: "var(--text-muted)", marginTop: 2 }}>
                            Event: <strong style={{ color: "var(--text-secondary)" }}>{rev.event_title || `Event #${rev.event_id}`}</strong>
                            {rev.created_at ? ` · ${formatDate(rev.created_at)}` : ""}
                          </div>
                        </div>

                        <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
                          <span style={{ color: "#facc15", fontWeight: 700, fontSize: 13.5 }}>
                            {"★".repeat(Number(rev.rating) || 0)}{"☆".repeat(Math.max(0, 5 - (Number(rev.rating) || 0)))} ({rev.rating}/5)
                          </span>
                          {!isStudent && (
                            <Link
                              to={`${basePath}/events/${rev.event_id}/report`}
                              className="btn btn-outline btn-sm"
                              style={{ padding: "4px 10px", fontSize: 11.5 }}
                            >
                              Report
                            </Link>
                          )}
                        </div>
                      </div>

                      <p style={{ margin: 0, fontSize: 13.5, color: "var(--text-secondary)", fontStyle: text ? "normal" : "italic" }}>
                        {text || "No written comment provided."}
                      </p>
                    </div>
                  );
                })}
              </div>
            )}
          </div>
        </div>
      )}

      <ReportConfigModal
        open={reportModalOpen}
        onClose={() => setReportModalOpen(false)}
        reportKey="event-reviews"
        defaultTitle="EventSphere Event Reviews & Feedback Report"
        defaultSubtitle="Verified Student Ratings, Sentiment & Written Feedback"
        availableEvents={eventsSummary.map((ev) => ({ id: ev.event_id, title: ev.event_title }))}
        availableColumns={reviewReportColumns}
        availableStatuses={reviewRatingStatuses}
        defaultOrientation="landscape"
        fetchDataFn={fetchReviewsReportData}
      />
    </div>
  );
}
