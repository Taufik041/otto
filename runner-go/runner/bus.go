package runner

import (
	"context"
	"fmt"
	"log"
	"strconv"
	"time"

	amqp "github.com/rabbitmq/amqp091-go"
)

const (
	connectAttempts = 30
	connectDelay    = 2 * time.Second // ~60s in total, while the broker comes up
)

// Dial connects to RabbitMQ, retrying while the broker comes up. The URL is never printed (it
// holds the password).
func Dial(url string) (*amqp.Connection, error) {
	for attempt := 1; attempt <= connectAttempts; attempt++ {
		conn, err := amqp.Dial(url)
		if err == nil {
			return conn, nil
		}
		log.Printf("[runner] bus connect attempt %d/%d failed: %v", attempt, connectAttempts, err)
		if attempt < connectAttempts {
			time.Sleep(connectDelay)
		}
	}
	return nil, fmt.Errorf("could not connect to the bus after %d attempts (%ds); check BUS_URL and that RabbitMQ is up",
		connectAttempts, int(connectAttempts*connectDelay/time.Second))
}

// Run connects, declares the session's two queues (durable, as the brain declares them), and
// serves actions one at a time. If the connection drops it reconnects and carries on, like
// aio_pika's robust connection; the idle clock keeps running across reconnects.
func (r *Runner) Run(ctx context.Context) error {
	sid := r.cfg.SessionID
	idle := time.Duration(r.cfg.IdleMinutes * float64(time.Minute))
	deadline := time.Now().Add(idle)
	for {
		conn, err := Dial(r.cfg.BusURL)
		if err != nil {
			return err
		}
		reason, err := r.session(ctx, conn, sid, time.Until(deadline))
		closed := conn.IsClosed()
		_ = conn.Close()
		if err != nil {
			return err
		}
		if reason == "lost" {
			log.Printf("[runner] lost the bus connection; reconnecting")
			continue
		}
		if !closed || reason != "closed" {
			LogExit(reason, r.cfg.IdleMinutes)
			return nil
		}
		deadline = time.Now().Add(idle)
	}
}

func (r *Runner) session(ctx context.Context, conn *amqp.Connection, sid string, idle time.Duration) (string, error) {
	ch, err := conn.Channel()
	if err != nil {
		return "", err
	}
	if err := ch.Qos(1, 0, false); err != nil {
		return "", err
	}
	for _, q := range []string{ActionsQueue(sid), ResultsQueue(sid)} {
		if _, err := ch.QueueDeclare(q, true, false, false, false, nil); err != nil {
			return "", err
		}
	}
	deliveries, err := ch.Consume(ActionsQueue(sid), "", false, false, false, false, nil)
	if err != nil {
		return "", err
	}
	log.Printf("[runner] Listening for actions on %s", ActionsQueue(sid))

	lost := conn.NotifyClose(make(chan *amqp.Error, 1))
	msgs := make(chan Message)
	go func() {
		defer close(msgs)
		for d := range deliveries {
			d := d
			msgs <- Message{Body: d.Body, Ack: func() error { return d.Ack(false) },
				Nack: func() error { return d.Nack(false, false) }}
		}
	}()
	publish := func(body []byte) error {
		return ch.PublishWithContext(ctx, "", ResultsQueue(sid), false, false, amqp.Publishing{Body: body})
	}
	reason, err := r.Serve(ctx, msgs, publish, max(idle, 0))
	if reason == "closed" && err == nil {
		select {
		case e := <-lost:
			if e != nil { // the broker or the network dropped us, not a clean close
				return "lost", nil
			}
		default:
		}
	}
	return reason, err
}

// pyNumberG is format(f, "g") for the idle message: 30 -> "30", 0.5 -> "0.5".
func pyNumberG(f float64) string { return strconv.FormatFloat(f, 'g', 6, 64) }
