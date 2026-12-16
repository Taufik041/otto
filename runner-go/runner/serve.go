package runner

import (
	"context"
	"log"
	"time"
)

// Message is one delivery from the actions queue.
type Message struct {
	Body []byte
	Ack  func() error
	Nack func() error // reject without requeueing
}

// Serve handles messages until control.shutdown, idle without any message, or the channel closes.
// Each result is published before its message is acked (runner/main.py: msg.process()). It
// returns why it stopped: "shutdown", "idle" or "closed".
func (r *Runner) Serve(ctx context.Context, msgs <-chan Message, publish func([]byte) error, idle time.Duration) (string, error) {
	timer := time.NewTimer(idle)
	defer timer.Stop()
	for {
		select {
		case <-ctx.Done():
			return "closed", ctx.Err()
		case <-timer.C:
			return "idle", nil
		case msg, open := <-msgs:
			if !open {
				return "closed", nil
			}
			result, stop := r.Process(msg.Body)
			if result != nil {
				if err := publish(result); err != nil {
					_ = msg.Nack()
					return "", err
				}
			}
			if err := msg.Ack(); err != nil {
				return "", err
			}
			if stop {
				return "shutdown", nil
			}
			// every action (control.ping included) restarts the idle clock
			if !timer.Stop() {
				select {
				case <-timer.C:
				default:
				}
			}
			timer.Reset(idle)
		}
	}
}

// LogExit prints why the runner stopped, as runner/main.py does.
func LogExit(reason string, idleMinutes float64) {
	switch reason {
	case "idle":
		log.Printf("[runner] idle: no actions for %s min; exiting", pyNumberG(idleMinutes))
	case "shutdown":
		log.Printf("[runner] shutdown requested; exiting")
	}
}
